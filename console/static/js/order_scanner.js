/* Only a captured still goes to MCP. The small motion samples never leave this page. */
(() => {
  "use strict";
  const WIDTH = 176, HEIGHT = 128, HOLD_MS = 1500;
  const instruction = "单据正放，四角入镜。识别只补空白字段，已有内容请手动修改。";
  function sample(ctx, video) {
    const w = video.videoWidth, h = video.videoHeight;
    ctx.drawImage(video, w * .06, h * .06, w * .88, h * .88, 0, 0, WIDTH, HEIGHT);
    const rgb = ctx.getImageData(0, 0, WIDTH, HEIGHT).data;
    const gray = new Uint8Array(WIDTH * HEIGHT);
    let paper = 0, edges = 0;
    const bands = new Set();
    for (let i = 0; i < gray.length; i++) {
      const j = i * 4;
      const v = gray[i] = (rgb[j] + 2 * rgb[j + 1] + rgb[j + 2]) >> 2;
      if (v > 144) paper++;
      if (i >= WIDTH && i % WIDTH &&
          (Math.abs(v - gray[i - 1]) > 30 || Math.abs(v - gray[i - WIDTH]) > 30)) {
        edges++;
        bands.add(Math.floor(i / (WIDTH * 16)));
      }
    }
    // Avoid uploading a dark/blank desk, a glare patch, or just a single page edge.
    return { gray, readable: paper > gray.length * .24 && edges > gray.length * .025 && bands.size >= 3 };
  }
  function difference(a, b) {
    let changed = 0;
    for (let i = 0; i < a.length; i++) if (Math.abs(a[i] - b[i]) > 19) changed++;
    return changed / a.length;
  }
  async function prepare(blob) {
    const bitmap = await createImageBitmap(blob, {imageOrientation: "from-image"});
    try {
      const longest = Math.max(bitmap.width, bitmap.height);
      if (longest < 1280) throw new Error("照片分辨率偏低，请切换手机后置摄像头再拍。");
      const canvas = document.createElement("canvas");
      // Normalize phone orientation, remove photo metadata and stay under the OCR size limits.
      const scale = Math.min(1, 3600 / longest);
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext("2d", {alpha:false}).drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      for (const quality of [.94, .86, .76]) {
        const jpg = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
        if (jpg?.size && jpg.size <= 8 * 1024 * 1024) return jpg;
      }
      throw new Error("图片过大，请降低手机拍摄分辨率后重试。");
    } finally { bitmap.close(); }
  }

  function mount({root, trigger, stamp, recognize, focusOn}) {
    const panel = root.querySelector("#order-scanner");
    const part = name => panel.querySelector("[data-scan-" + name + "]");
    const video = panel.querySelector("video"), auto = part("auto"), shoot = part("shoot");
    const qr = part("qr"), approve = part("approve"), message = part("status"), guide = part("guide");
    const canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    const ctx = canvas.getContext("2d", {willReadFrequently: true});
    let camera = null, connection = 0, streamEpoch = 0, online = false, shooting = null, processing = false, interval = 0;
    let reference, stableAt, oldPage, previousFrame, lastTick, consumed = false;
    let waitForRemoval = false, clearFrames = 0;
    const allowed = () => online && Boolean(video.srcObject) && !document.hidden && !root.hidden && !!root.getClientRects().length &&
      !document.querySelector("dialog[open]") && Boolean(stamp());
    function say(text, error = false) {
      message.textContent = text;
      message.classList.toggle("is-error", error);
    }
    const reset = () => { reference = null; stableAt = 0; };
    const hint = text => { if (guide.textContent !== text) guide.textContent = text; };
    function update() {
      const connected = online && Boolean(video.srcObject);
      shoot.disabled = !connected || !!shooting || processing || !stamp() || video.readyState < 2;
      auto.disabled = !connected || processing || !!shooting;
      part("upload").disabled = processing || !!shooting || !stamp();
      trigger.setAttribute("aria-expanded", String(!panel.hidden));
      trigger.querySelector("span").textContent = connected ? "查看取景" : "手机扫描";
    }
    function tick() {
      const now = performance.now();
      if (!online || shooting || processing || video.readyState < 2 || !video.videoWidth ||
          !auto.checked || !allowed() || video.paused) {
        reset();
        return;
      }
      if (now - lastTick > 550) reset();
      // Some browsers advance currentTime while WebRTC repeats the last decoded frame.
      const frameCount = video.getVideoPlaybackQuality?.().totalVideoFrames || video.currentTime;
      if (previousFrame === frameCount) return;
      previousFrame = frameCount;
      lastTick = now;
      if (consumed && !waitForRemoval) return;
      const frame = sample(ctx, video);
      if (waitForRemoval) {
        // Encoding and exposure can change on a stationary sheet. Require a clear
        // desk between automatic scans, even after the operator opens a new draft.
        clearFrames = frame.readable ? 0 : clearFrames + 1;
        if (clearFrames >= 3) waitForRemoval = false;
        if (!consumed) hint("请先移开上一张单据，让桌面露出来，再放下一张。");
        reset();
        return;
      }
      if (!frame.readable) {
        reset();
        hint("等待单据。请让文字清晰、光线均匀，单据占满画面。");
        return;
      }
      if (oldPage && difference(frame.gray, oldPage) < .055) {
        reset();
        hint("画面和上一张相似。请换单或手动拍照。");
        return;
      }
      if (!reference || difference(reference, frame.gray) > .016) {
        reference = frame.gray;
        stableAt = now;
        hint("已检测到单据，请移开手并保持静止。");
        return;
      }
      if (now - stableAt >= HOLD_MS) capture(frame.gray);
      else if (now - stableAt >= 600) hint("单据已放稳，即将拍照…");
    }
    function capture(gray) {
      update();
      if (shoot.disabled || !camera || !allowed()) return;
      const current = stamp();
      if (!current) return;
      const sheet = gray || sample(ctx, video).gray;
      shooting = {current, streamEpoch};
      reset();
      if (camera.shoot()) {
        // A new ticket can be opened while the phone is still transferring this photo.
        oldPage = sheet;
        waitForRemoval = true;
        clearFrames = 0;
      } else {
        shooting = null;
        say("暂时无法拍照，请重新连接。", true);
      }
      update();
    }
    async function receive(blob, id) {
      const job = shooting;
      shooting = null;
      if (!job || connection !== id) return;
      processing = true;
      consumed = true;
      say("正在处理照片…");
      hint("请保留当前单据，识别后核对收发双方和货物资料。");
      update();
      try {
        const image = await prepare(blob);
        if (connection !== id) return;
        const applicable = () => connection === id && job.streamEpoch === streamEpoch && allowed();
        if (!applicable() || stamp() !== job.current) throw new Error("连接或本票已有变化，照片未使用。");
        say("正在识别，手工输入优先…");
        const result = await recognize(image, job.current, applicable);
        if (connection !== id) return;
        if (result?.recognition?.status !== "done") {
          throw new Error(result?.message || "未能回填，请核对本票状态后手动重拍。");
        }
        say("识别完成，请核对表单。");
        hint("本票已拍。移开单据后点「新开一票」，重拍只补空白项。");
      } catch (error) {
        if (connection !== id) return;
        say(error instanceof DOMException ? "照片读取失败，请重拍。" : error.message, true);
        hint("已暂停自动拍。请核对当前票后手动重试。");
      } finally {
        if (connection === id) { processing = false; update(); }
      }
    }
    function close() {
      connection++;
      clearInterval(interval);
      camera?.close();
      camera = null;
      shooting = oldPage = previousFrame = null;
      processing = online = auto.checked = consumed = waitForRemoval = false;
      reset();
      qr.hidden = approve.hidden = part("live").hidden = panel.hidden = true;
      qr.removeAttribute("src");
      part("link").hidden = false;
      hint(instruction);
      update();
    }
    function pair() {
      close();
      const id = connection;
      panel.hidden = false;
      update();
      focusOn(panel.querySelector("h2"));
      const supported = window.isSecureContext && window.RTCPeerConnection && window.LineCamera;
      part("instructions").hidden = part("retry").hidden = !supported;
      if (!supported) {
        say("此页无法直连手机。请通过 HTTPS 在支持直连的浏览器打开后台，或选择本机图片。", true);
        return;
      }
      say("正在生成配对码…");
      camera = window.LineCamera({
        endpoint: "/waybills/order-camera", video, qr, approve,
        say: text => {
          if (connection === id) say(text === "手机已连接" ? "手机已连接，等待拍照。" : text);
        },
        ready: ready => {
          if (connection !== id) return;
          if (ready) {
            if (shooting) { consumed = true; shooting = null; hint("请确认取景后手动重拍。"); }
            online = true;
            part("link").hidden = true;
            part("live").hidden = false;
          }
          update();
        },
        disconnected: () => {
          if (connection !== id) return;
          streamEpoch++;
          shooting = previousFrame = null;
          online = auto.checked = false;
          part("link").hidden = false;
          part("live").hidden = true;
          hint(instruction);
          reset();
          update();
        },
        receive: blob => receive(blob, id),
      });
      say("请用手机扫描下方二维码。");
      interval = window.setInterval(tick, 200);
    }
    video.addEventListener("loadeddata", update);
    video.addEventListener("playing", update);
    auto.addEventListener("change", () => {
      reset();
      if (auto.checked) {
        if (!consumed) hint("请放好单据。画面清晰并静止约 1.5 秒后自动拍照。");
        else hint("本票已拍。可手动重拍，或点「新开一票」继续。");
      } else hint(instruction);
    });
    shoot.addEventListener("click", () => capture());
    part("retry").addEventListener("click", pair);
    part("upload").addEventListener("click", () => {
      const upload = root.querySelector('[data-order-command="image"]');
      if (!stamp() || !upload || upload.disabled) return;
      close();
      upload.focus();
      upload.click();
    });
    part("close").addEventListener("click", () => { close(); trigger.focus(); });
    trigger.addEventListener("click", () => panel.hidden ? pair() : focusOn(panel.querySelector("h2")));
    window.addEventListener("pagehide", close);
    document.addEventListener("visibilitychange", reset);
    return {
      update, close,
      newTicket() {
        shooting = null;
        consumed = false;
        reset();
        if (online) { say("手机已连接，请更换单据。"); hint(instruction); }
        update();
      },
      pause() {
        reset();
        if (auto.checked) { auto.checked = false; hint("切换记录后已关闭自动拍，请先核对当前票。"); }
        update();
      },
    };
  }
  window.BoyiOrderScanner = {mount};
})();
