/* LAN-only WebRTC. Only the one-use invitation is in the URL fragment. */
(() => {
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const maxBytes = 15 * 1024 * 1024;
  async function signal(url, body) {
    const response = await fetch(url, {
      method: "POST", headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
      body: JSON.stringify(body), keepalive:body.op==="end", signal: AbortSignal.timeout(12000)
    });
    const result = await response.json();
    if (!result.ok) throw Object.assign(new Error(result.message || "连接失败，请重新扫码。"),{status:response.status});
    return result;
  }
  const peer = () => new RTCPeerConnection({iceServers: []});
  async function local(pc, description) {
    await pc.setLocalDescription(description);
    for (let i = 0; i < 60 && pc.iceGatheringState !== "complete"; i++) await delay(100);
    return pc.localDescription.sdp;
  }
  async function photograph(track, video) {
    if (window.ImageCapture && ImageCapture.prototype.takePhoto) {
      try {
        const photo = await new ImageCapture(track).takePhoto();
        if (photo.type === "image/jpeg" && photo.size <= maxBytes) return photo;
      } catch { /* Capture the local full-size video frame if still capture is unsupported. */ }
    }
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    if (Math.max(canvas.width, canvas.height) < 1280) throw new Error("摄像头分辨率过低，请切换浏览器或设备。");
    canvas.getContext("2d").drawImage(video, 0, 0);
    return new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.96));
  }
  async function sendPhoto(channel, blob, id, limit = maxBytes) {
    if (!blob || blob.size > limit) throw new Error("照片过大或拍摄失败，请重拍。");
    channel.send(JSON.stringify({id, size: blob.size}));
    for (let pos = 0; pos < blob.size; pos += 16384) {
      while (channel.readyState === "open" && channel.bufferedAmount > 524288) await delay(20);
      if (channel.readyState !== "open") return;
      channel.send(await blob.slice(pos, pos + 16384).arrayBuffer());
    }
  }
  function phonePage() {
    const [pair, invite] = location.hash.substring(1).split(".");
    history.replaceState(null, "", location.pathname);
    const video = document.querySelector("video"), status = document.querySelector("#phone-status");
    const start = document.querySelector("#phone-open"), stop = document.querySelector("#phone-stop");
    let phone, stream, pc, channel, stopped = false, connecting = false, busy = false, retries = 0;
    const post = (op, data = {}) => signal("/line-camera/signal", {pair, phone, op, ...data});
    const say = text => {status.textContent = text;};
    const awake = document.querySelector("#phone-awake");
    const batch = document.querySelector("#phone-batch");
    const next = document.querySelector("#phone-next");
    const add = document.querySelector("#phone-add");
    const localFiles = document.querySelector("#phone-local");
    const chooseFiles = document.querySelector("#phone-files");
    function pauseBatch() {
      if (!batch) return;
      clearTimeout(retryTimer);
      offered = "";
      next.hidden = true;
      next.disabled = true;
    }
    let context = null, outgoing = [], offered = "", retryTimer;
    function offerFile() {
      if (stopped || !batch || !context || channel?.readyState !== "open" || !outgoing.length || offered || busy) return;
      const job = outgoing[0];
      offered = job.id;
      channel.send(JSON.stringify({offerFile:job.id, tag:job.tag, name:job.name, size:job.blob.size}));
      document.querySelector("#phone-queue").textContent = "待接收 " + outgoing.length + " 份";
      clearTimeout(retryTimer);
      retryTimer = setTimeout(() => {offered = ""; offerFile();}, 35000);
    }
    function enqueue(blob, name, tag) {
      if (!blob || !blob.size || blob.size > 20 * 1024 * 1024) {
        say("未发送 " + name + "，单份须在 20 MB 以内。"); return;
      }
      outgoing.push({blob, name, tag, id:crypto.randomUUID()});
      document.querySelector("#phone-queue").textContent = "待接收 " + outgoing.length + " 份";
      offerFile();
    }
    if (batch) {
      add.onclick = async () => {
        if (!context || stopped || busy || !stream) return;
        const tag = context.tag;
        add.disabled = busy = true;
        try {
          const track = stream.getVideoTracks()[0];
          if (track.muted || track.readyState !== "live" || video.readyState < 2) throw new Error();
          enqueue(await photograph(track,video), "手机扫描-" + Date.now() + ".jpg",tag);
        } catch {say("拍摄失败，请检查画面后重拍。");}
        finally {add.disabled = busy = false; offerFile();}
      };
      next.onclick = () => {
        if (!context?.hasNext || channel?.readyState !== "open" || busy) return;
        next.disabled = add.disabled = chooseFiles.disabled = true;
        channel.send(JSON.stringify({next:true,tag:context.tag}));
      };
      chooseFiles.onclick = () => {
        if (!context) return;
        localFiles.dataset.tag = context.tag;
        localFiles.click();
      };
      localFiles.onchange = () => {
        for (const file of localFiles.files) enqueue(file,file.name,localFiles.dataset.tag);
        localFiles.value = "";
      };
    }
    function handleBatch(link, raw) {
      if (!batch || !raw.startsWith("{")) return false;
      let event;
      try {event=JSON.parse(raw);} catch {return true;}
      if (event.context && typeof event.context.tag === "string" && typeof event.context.title === "string") {
        context = event.context;
        batch.hidden = false;
        document.querySelector("#phone-target").textContent = context.title.slice(0,180);
        next.hidden = !context.hasNext;
        next.disabled = chooseFiles.disabled = false;
        add.disabled = busy;
        offerFile();
      } else if (event.accept && event.accept === offered && outgoing[0]?.id === offered) {
        const job = outgoing[0];
        sendPhoto(link, job.blob, job.id, 20 * 1024 * 1024).catch(() => say("传输中断，连接恢复后续传。"));
      } else if (event.received && event.received === outgoing[0]?.id) {
        clearTimeout(retryTimer);
        outgoing.shift(); offered = "";
        document.querySelector("#phone-queue").textContent = event.failed ? "本页未归档，请在电脑上检查并重试。" : "已接收，请在电脑核对。";
        offerFile();
      }
      return true;
    }
    let wake = null, wakeEpoch = 0;
    function releaseScreen() {
      wakeEpoch++;
      const active = wake;
      wake = null;
      active?.release().catch(() => {});
    }
    async function keepScreen() {
      releaseScreen();
      if (stopped || document.hidden || channel?.readyState !== "open") return;
      const epoch = wakeEpoch;
      say("已连接。请保持亮屏，在电脑上拍摄。");
      if (!awake || !navigator.wakeLock?.request) return;
      awake.parentElement.hidden = false;
      if (!awake.checked) return;
      try {
        const active = await navigator.wakeLock.request("screen");
        if (epoch !== wakeEpoch || stopped || document.hidden || channel?.readyState !== "open") {
          active.release().catch(() => {});
          return;
        }
        wake = active;
        say("已连接。扫描中保持亮屏，拍照由电脑控制。");
        active.addEventListener("release", () => {
          if (wake !== active) return;
          wake = null;
          awake.checked = false;
          if (!stopped && !document.hidden) say("系统已停止保持亮屏。请手动保持亮屏。");
        });
      } catch {
        if (epoch !== wakeEpoch || stopped) return;
        awake.checked = false;
        say("已连接。系统未允许保持亮屏，请手动保持亮屏。");
      }
    }
    awake?.addEventListener("change", keepScreen);
    function close(message) {
      stopped = true;
      clearTimeout(retryTimer); outgoing = []; context = null;
      if (batch) batch.hidden = true;
      releaseScreen();
      if (awake) awake.parentElement.hidden = true;
      pc?.close();
      stream?.getTracks().forEach(track => track.stop());
      video.srcObject = null;
      stop.hidden = true;
      start.hidden = true;
      say(message);
      if (phone) { post("end").catch(() => {}); phone = ""; }
    }
    async function connect() {
      if (connecting || stopped || !stream || document.hidden || !navigator.onLine) return;
      connecting = true;
      try {
        pc?.close();
        const current = pc = peer();
        const track = stream.getVideoTracks()[0];
        const sender = current.addTrack(track, stream);
        channel = current.createDataChannel("capture");
        const link = channel;
        link.onclose = () => {
          if (!stopped && pc === current) {
            pauseBatch();
            releaseScreen();
            if (!document.hidden) say("电脑已断开，正在检查连接。");
          }
        };
        link.onopen = async () => {
          if (stopped || current !== pc) return;
          retries = 0;
          offered = ""; context = null;
          if (batch) batch.hidden = true;
          keepScreen();
          const params = sender.getParameters();
          if (params.encodings.length) {
            params.encodings[0].maxBitrate = 1200000;
            params.encodings[0].scaleResolutionDownBy = Math.max(1, video.videoWidth / 960);
            await sender.setParameters(params).catch(() => {});
          }
        };
        link.onmessage = async e => {
          if (current !== pc) return;
          if (e.data === "end") { phone = ""; close("电脑已关闭扫描。"); return; }
          if (typeof e.data === "string" && handleBatch(link,e.data)) return;
          if (typeof e.data !== "string" || busy || document.hidden || !/^[\da-f-]{36}$/i.test(e.data)) return;
          const id = e.data;
          busy = true;
          try {
            if (track.muted || track.readyState !== "live" || video.readyState < 2) throw new Error("相机画面已暂停。");
            await sendPhoto(link, await photograph(track, video), id);
          } catch {
            if (link.readyState === "open") link.send(JSON.stringify({id, error: true}));
          } finally { busy = false; }
        };
        say("正在连接电脑，请保持网页打开。");
        const offer = await post("offer", {sdp: await local(current, await current.createOffer())});
        for (let i = 0; i < 24 && pc === current && !stopped; i++) {
          const state = await post("state");
          if (state.generation === offer.generation && state.sdp) {
            await current.setRemoteDescription({type:"answer", sdp:state.sdp});
            return;
          }
          await delay(700);
        }
        if (pc === current) throw new Error("未连接到电脑，请检查办公室网络。");
      } catch (err) {
        if (!stopped && !document.hidden) say("连接中断，请检查网络，或重新扫码。");
      } finally { connecting = false; }
    }
    if (!pair || !invite || !navigator.mediaDevices || !window.RTCPeerConnection) {
      say("请用系统浏览器打开电脑上的 HTTPS 配对二维码。");
      start.disabled = true;
      return;
    }
    start.onclick = async () => {
      start.disabled = true;
      try {
        stream = await navigator.mediaDevices.getUserMedia({audio:false, video:{
          facingMode:{ideal:"environment"}, width:{ideal:3840}, height:{ideal:2160}, frameRate:{ideal:15}
        }});
        video.srcObject = stream;
        await video.play();
        const claim = await post("claim", {invite});
        phone = claim.phone;
        start.hidden = true;
        stop.hidden = false;
        say("请在电脑上核对配对码 " + claim.pin + " 并确认连接。");
        while (!stopped) {
          if ((await post("state")).approved) break;
          await delay(900);
        }
        if (stopped) return;
        const pause = () => {
          if (stopped) return;
          pauseBatch();
          releaseScreen();
          if (channel?.readyState === "open") channel.send('{"paused":true}');
          pc?.close(); pc = null;
          say("画面已暂停，回到前台并保持联网。");
        };
        document.addEventListener("visibilitychange", () => document.hidden ? pause() : connect());
        window.addEventListener("offline", pause);
        window.addEventListener("online", connect);
        stream.getVideoTracks()[0].onended = () => close("摄像头已关闭，请重新扫码。");
        await connect();
        while (!stopped) {
          await delay(5000);
          if (stopped || connecting || document.hidden || !navigator.onLine) continue;
          if (channel?.readyState === "open" && !["failed","disconnected","closed"].includes(pc?.connectionState)) { retries = 0; continue; }
          try { await post("state"); }
          catch { close("配对已结束，请重新扫码。"); return; }
          if (retries++ < 3) await connect();
          else close("未能直连，请确认办公室网络允许设备互访后重新扫码。");
        }
      } catch (err) {
        close(err.name === "NotAllowedError" ? "请允许相机权限并重新扫码。" : "连接失败，请重新扫码。");
      }
    };
    stop.onclick = () => close("已断开。");
    window.addEventListener("pagehide", () => close("已断开。"));
  }

  function desktop({video, qr, approve, say, ready, receive, disconnected, batch, endpoint = "/line-waybills/camera"}) {
    let pair, pc, channel, closed = false, generation = 0, request = null, timer;
    const post = (op, data = {}) => signal(endpoint, {op, pair, ...data});
    const accepted = new Map();
    function sync() {
      if (!closed && batch && channel?.readyState === "open") {
        channel.send(JSON.stringify({context:batch.current()}));
      }
    }
    function ack(link,id,failed) {
      if (!closed && link===channel && link?.readyState==="open") link.send(JSON.stringify({received:id,failed}));
    }
    function offer(link, data) {
      if (!batch || request || !video.srcObject || typeof data.offerFile!=="string"
          || !/^[a-f\d-]{36}$/i.test(data.offerFile) || !Number.isInteger(data.size) || data.size<1
          || data.size>20*1024*1024 || typeof data.tag!=="string" || typeof data.name!=="string") return;
      const id = data.offerFile;
      if (accepted.has(id)) {
        accepted.get(id).then(failed => ack(link,id,failed));
        return;
      }
      request = {id,tag:data.tag,name:data.name.slice(-180),size:data.size,left:0,chunks:[]};
      ready(false);
      link.send(JSON.stringify({accept:id}));
      timer=setTimeout(() => {
        request=null; ready(channel.readyState==="open"); say("等待手机续传，请保持画面打开。");
      },30000);
    }
    // Wake the long idle poll as soon as the phone pauses or the data channel drops.
    let wake;
    function waitForSignal() {
      return new Promise(resolve => {
        const idle = channel?.readyState === "open" && video.srcObject;
        const handle = setTimeout(resolve, idle ? 15000 : 900);
        wake = () => { clearTimeout(handle); resolve(); };
      }).finally(() => { wake = undefined; });
    }
    const reset = message => {
      wake?.();
      request = null;
      clearTimeout(timer);
      ready(false);
      disconnected?.();
      video.srcObject = null;
      say(message);
    };
    function install(link) {
      channel = link;
      channel.binaryType = "arraybuffer";
      link.onopen = () => { if (link===channel && !closed) { ready(true); say("手机已连接"); sync(); } };
      link.onclose = () => { if (link === channel && !closed) reset("画面已断开，等待手机重新连接。"); };
      link.onmessage = event => {
        if (link !== channel || closed) return;
        if (typeof event.data === "string") {
          let data;
          try { data = JSON.parse(event.data); } catch { return; }
          if (data.paused) { reset("手机画面已暂停，等待重新连接。"); return; }
          if (batch && data.next) { if (data.tag===batch.current().tag) batch.next(); sync(); return; }
          if (batch && data.offerFile) { offer(link,data); return; }
          if (!request || data.id !== request.id) return;
          if (data.error || !Number.isInteger(data.size) || data.size < 1 || (request.size ? data.size !== request.size : data.size > maxBytes)) {
            request = null; clearTimeout(timer); say("拍摄失败，请检查相机和分辨率后重拍。"); ready(true); return;
          }
          request.left = data.size;
          request.chunks = [];
        } else if (request?.left > 0 && event.data.byteLength <= request.left) {
          request.chunks.push(event.data);
          request.left -= event.data.byteLength;
          if (!request.left) {
            const blob = new Blob(request.chunks, {type:"image/jpeg"});
            clearTimeout(timer);
            const job = request;
            request = null;
            if (!batch) { receive(blob); return; }
            const done = Promise.resolve().then(() => receive(blob,job)).then(() => false, () => true);
            if (job.size) {
              accepted.set(job.id,done);
              done.then(failed => ack(link,job.id,failed));
            }
            ready(true);
            sync();
          }
        }
      };
    }
    async function poll() {
      try {
        const created = await post("create");
        pair = created.pair;
        if (closed) { await post("end"); return; }
        qr.src = created.qr;
        qr.hidden = false;
        let failures = 0;
        while (!closed) {
          let state;
          try { state = await post("state"); failures = 0; }
          catch (err) {
            if ((err.status >= 400 && err.status < 500) || ++failures > 2) throw err;
            await delay(1500); continue;
          }
          if (closed) break;
          if (state.pin) qr.hidden = true;
          approve.hidden = !state.pin || state.approved;
          if (!approve.hidden) {
            approve.textContent = "确认连接 · " + state.pin;
            say("请核对手机和电脑的配对码");
          }
          if (state.sdp && state.generation !== generation) {
            if (generation) reset("手机正在重新连接，请核对新画面。");
            generation = state.generation;
            channel = null;
            pc?.close();
            const current = pc = peer();
            current.ontrack = e => { if (current === pc && !closed) video.srcObject = e.streams[0]; };
            current.ondatachannel = e => { if (current === pc && !closed) install(e.channel); };
            current.onconnectionstatechange = () => {
              if (!closed && pc === current && ["disconnected", "failed", "closed"].includes(current.connectionState))
                reset("画面已断开，请检查手机网络。");
            };
            await current.setRemoteDescription({type:"offer", sdp:state.sdp});
            await post("answer", {generation, sdp:await local(current, await current.createAnswer())});
          }
          if (!closed) await waitForSignal();
        }
      } catch (err) {
        if (!closed) {
          qr.hidden = approve.hidden = true;
          pc?.close();
          reset(err.message + " 请重新配对。");
        }
      }
    }
    approve.onclick = () => post("approve").catch(err => say(err.message));
    poll();
    return {
      sync,
      shoot() {
        if (closed || channel?.readyState !== "open" || request || !video.srcObject) return;
        ready(false); say("正在接收原图…");
        // A timed-out transfer can still have bytes queued on the ordered data channel.
        // Ignore them until this capture's own header arrives.
        request = {id: crypto.randomUUID(), left: 0, chunks: [], tag:batch?.current().tag};
        try { channel.send(request.id); }
        catch { reset("连接已中断，请重新配对。"); return false; }
        timer = setTimeout(() => { request = null; ready(channel.readyState === "open"); say("接收超时，请重拍。"); }, 25000);
        return true;
      },
      close() {
        if (closed) return;
        closed = true; clearTimeout(timer); wake?.();
        if (channel?.readyState === "open") { try { channel.send("end"); } catch { /* Already disconnected. */ } }
        pc?.close();
        if (pair) post("end").catch(() => {});
        video.srcObject = null;
      }
    };
  }
  if (document.body.classList.contains("lc-phone")) phonePage();
  else window.LineCamera = desktop;
})();
