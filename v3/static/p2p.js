/* P2P 直连传输层（远端页面用）—— 按「主机名 + PIN」连接
 *
 * 教室电脑是 WebRTC 主机；这个文件让手机通过信令找到它，然后：
 *   - 屏幕画面 → 媒体轨道（<video>，再由页面画到 canvas）
 *   - 所有命令   → 数据通道，格式与 /api/rpc 完全一致
 *   - 文件传输   → 数据通道按块读写
 *
 * 信令服务器只转发 SDP/ICE，看不到画面、命令和文件。
 */
const P2P = (() => {
  const S = {
    hostname: "",
    pin: "",
    ws: null,
    pc: null,
    dc: null,
    stream: null,
    authorized: false,
    connecting: false,
    serverUrl: "",
    lastError: "",
    seq: 0,
    pending: new Map(),
    tracks: { video: [], audio: [] },   // video[0]=屏幕，之后加进来的就是摄像头
    videoWaiters: [],
    stateCbs: [],
    hostId: "",        // 主机的信令 id（对讲时要把 offer 发给它）
    mode: "screen",    // screen=远程控制；camera=班级监控
  };

  const selfId = "web-" + Math.random().toString(36).slice(2, 10);
  const LS_ROOM = "cc_p2p_room";
  const LS_PIN = "cc_p2p_pin";

  function signalWs() {
    let base = (window.CC_SIGNAL || "").trim().replace(/\/+$/, "");
    if (!base) base = "wss://signal.xhzx.qzz.io";
    if (!/\/ws$/.test(base)) base += "/ws";
    return base;
  }

  function iceUrl() {
    let base = (window.CC_SIGNAL || "").trim().replace(/\/+$/, "");
    if (!base) base = "wss://signal.xhzx.qzz.io";
    // fetch 只支持 http(s)：之前这里返回 wss://，每次连接都先失败一次再兜底，白等一截
    base = base.replace(/^wss:\/\//i, "https://").replace(/^ws:\/\//i, "http://");
    return base.replace(/\/ws$/, "") + "/ice";
  }

  /** 清掉上一次连接的残留：WS / PeerConnection / DataChannel / 轨道 / 未完成的请求 */
  function reset(force) {
    if (S.connecting && !force) return;   // 正在连接时不要拆台
    try { if (S.pc) { S.pc.ontrack = null; S.pc.ondatachannel = null; S.pc.onicecandidate = null; S.pc.close(); } } catch (e) { /* ignore */ }
    try { if (S.dc) S.dc.close(); } catch (e) { /* ignore */ }
    try { if (S.ws) { S.ws.onmessage = null; S.ws.onclose = null; S.ws.close(); } } catch (e) { /* ignore */ }
    try {
      S.tracks.video.forEach((t) => { try { t.stop(); } catch (e) { /* ignore */ } });
      S.tracks.audio.forEach((t) => { try { t.stop(); } catch (e) { /* ignore */ } });
    } catch (e) { /* ignore */ }
    S.pc = null;
    S.dc = null;
    S.ws = null;
    S.stream = null;
    S.tracks = { video: [], audio: [] };
    S.authorized = false;
    S.pending.clear();
    S.hostId = "";
  }

  // ---------------------------------------------------- 连接遮罩（火箭进度条）
  const connUI = {
    el: null,
    pct: 0,
    timer: null,
    show(text) {
      if (this.el) { this.setText(text); return; }
      const mask = document.createElement("div");
      mask.className = "cc-conn-mask";
      mask.innerHTML =
        '<div class="cc-conn-card">' +
        '<div class="cc-conn-title">正在建立加密连接</div>' +
        '<div class="cc-conn-sub" id="cc-conn-sub"></div>' +
        '<div class="cc-conn-pct" id="cc-conn-pct">0%</div>' +
        '<div class="cc-rocket-track">' +
        '<div class="cc-rocket-fill" id="cc-rocket-fill"></div>' +
        '<div class="cc-rocket cc-rocket-fly" id="cc-rocket">🚀</div>' +
        "</div>" +
        "</div>";
      document.body.appendChild(mask);
      this.el = mask;
      this.pct = 8;
      this.slow = false;
      this.t0 = Date.now();
      this.paint();
      // 慢慢爬升到 90%，真连上再跳到 100%；顺便按耗时给用户提示
      this.watch = setInterval(() => {
        // 已经连上就立刻收掉遮罩，不再等 done()
        if (S.dc && S.dc.readyState === "open") {
          connUI.done("加密通道已建立");
        }
      }, 500);
      this.timer = setInterval(() => {
        if (this.pct < 90) { this.pct = Math.min(90, this.pct + Math.random() * 7 + 2); this.paint(); }
        const sec = (Date.now() - this.t0) / 1000;
        if (sec > 40 && !this.slow) {
          this.slow = true;
          this.setFailed();
        } else if (sec > 18 && !this.slow) {
          this.setText("网络打洞较慢，继续尝试中…（同一 WiFi 下用局域网地址会快很多）");
        }
      }, 420);
    },
    setFailed() {
      const sub = document.getElementById("cc-conn-sub");
      if (sub) {
        sub.innerHTML = "打洞没有成功：可能是运营商/路由器限制。<br>"
          + "建议：① 手机改用热点或换网络；② 同一 WiFi 下直接开 "
          + "<b>http://192.168.1.19:8848/</b>（更快更稳）";
        sub.style.color = "#b3261e";
      }
      const card = this.el && this.el.querySelector(".cc-conn-card");
      if (card && !document.getElementById("cc-conn-retry")) {
        const btn = document.createElement("button");
        btn.id = "cc-conn-retry";
        btn.className = "btn primary";
        btn.style.cssText = "margin-top:12px;width:100%";
        btn.textContent = "重新连接";
        btn.onclick = () => {
          this.hide();
          const room = S.hostname || savedRoom();
          const pin = S.pin || savedPin();
          connect(room, pin, S.mode).catch(() => {});
        };
        card.appendChild(btn);
      }
    },
    setText(text) {
      const el = document.getElementById("cc-conn-sub");
      if (el && text) el.textContent = text;
    },
    paint() {
      const fill = document.getElementById("cc-rocket-fill");
      const rocket = document.getElementById("cc-rocket");
      const pctEl = document.getElementById("cc-conn-pct");
      const v = Math.max(0, Math.min(100, Math.round(this.pct)));
      if (fill) fill.style.width = v + "%";
      if (rocket) rocket.style.left = v + "%";
      if (pctEl) pctEl.textContent = v + "%";
    },
    done(text) {
      clearInterval(this.watch);
      if (!this.el) return;
      this.pct = 100;
      this.paint();
      this.setText(text || "加密通道已建立");
      clearInterval(this.timer);
      const mask = this.el;
      this.el = null;
      setTimeout(() => { try { mask.remove(); } catch (e) { /* ignore */ } }, 420);
    },
    hide() {
      clearInterval(this.timer);
      clearInterval(this.watch);
      if (this.el) { try { this.el.remove(); } catch (e) { /* ignore */ } }
      this.el = null;
    },
  };

  function emit() {
    // 兜底：连接成功但遮罩还挂着的情况（含重试后成功），这里统一收掉
    if (connUI.el && S.dc && S.dc.readyState === "open") {
      connUI.done("加密通道已建立");
    }
    S.stateCbs.forEach((cb) => { try { cb(status()); } catch (e) { /* ignore */ } });
  }

  function status() {
    return {
      hostname: S.hostname,
      mode: S.mode,
      connected: !!(S.dc && S.dc.readyState === "open"),
      authorized: S.authorized,
      connecting: S.connecting,
      error: S.lastError,
      hasVideo: !!S.stream,
    };
  }

  const ICE_CACHE_KEY = "cc_ice_servers";
  let icePromise = null;

  /** ICE 配置：进程内缓存 + 会话缓存，之后每次连接都不再等这个请求 */
  async function fetchIce() {
    try {
      const cached = sessionStorage.getItem(ICE_CACHE_KEY);
      if (cached) {
        const d = JSON.parse(cached);
        if (d && Array.isArray(d.servers) && d.ts && Date.now() - d.ts < 30 * 60 * 1000) {
          return d.servers;
        }
      }
    } catch (e) { /* 忽略 */ }
    try {
      const r = await fetch(iceUrl(), { cache: "no-store" });
      const d = await r.json();
      const servers = d.iceServers || [];
      try {
        sessionStorage.setItem(ICE_CACHE_KEY, JSON.stringify({ ts: Date.now(), servers: servers }));
      } catch (e) { /* 忽略 */ }
      return servers;
    } catch (e) {
      return [{ urls: ["stun:stun.cloudflare.com:3478"] }];
    }
  }

  /** 提前把 ICE 配置拉好，用户点连接时就不用等 */
  function warmIce() {
    if (!icePromise) icePromise = fetchIce().catch(() => []);
    return icePromise;
  }

  function waitVideo(timeout) {
    if (S.stream) return Promise.resolve(S.stream);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("没有收到画面")), timeout || 15000);
      S.videoWaiters.push((s) => { clearTimeout(timer); resolve(s); });
    });
  }

  function send(obj) {
    if (!S.ws || S.ws.readyState !== 1) throw new Error("信令未连接");
    S.ws.send(JSON.stringify(obj));
  }

  async function connect(hostname, pin, mode) {
    // 偶发打洞失败很常见：第一次失败自动重试一次，成功率提升非常明显
    try {
      return await connectOnce(hostname, pin, mode);
    } catch (e) {
      if (/正在连接|还没结束/.test(e.message || "")) throw e;
      await new Promise((r) => setTimeout(r, 1500));
      return connectOnce(hostname, pin, mode);
    }
  }

  async function connectOnce(hostname, pin, mode) {
    S.mode = mode === "camera" ? "camera" : "screen";
    if (S.connecting) {
      // 已经有一次连接在进行：等它出结果，最多等 25 秒
      for (let i = 0; i < 100 && S.connecting; i++) {
        await new Promise((r) => setTimeout(r, 250));
      }
      if (S.connecting) throw new Error("上一次连接还没结束，请稍等再试");
      if (S.dc && S.dc.readyState === "open") return status();
    }
    reset(true);                   // 上一次失败的连接必须先清干净
    connUI.show("");   // 副标题留空，只在慢/失败时提示
    S.hostname = String(hostname || "").trim().toLowerCase().slice(0, 24);
    S.pin = String(pin || "").replace(/\D/g, "");
    if (!/^[a-z0-9][a-z0-9-]{2,22}[a-z0-9]$/.test(S.hostname)) {
      throw new Error("主机名格式不对：4~24 位小写字母/数字/连字符，例如 cc-1a2b3c");
    }
    if (!S.pin) throw new Error("请填写 PIN 码");
    localStorage.setItem(LS_ROOM, S.hostname);
    localStorage.setItem(LS_PIN, S.pin);

    S.connecting = true;
    S.lastError = "";
    S.authorized = false;
    const t0 = Date.now();
    emit();

    try {
      await new Promise((resolve, reject) => {
        // id 后缀告诉主机这次要什么：_c=摄像头+麦克风，_s=屏幕
        const sid = selfId + (S.mode === "camera" ? "_c" : "_s");
        const url = signalWs() + "?role=viewer&id=" + sid + "&room=" + encodeURIComponent(S.hostname)
          + "&name=" + encodeURIComponent("手机");
        let ws;
        try { ws = new WebSocket(url); } catch (e) { reject(e); return; }
        S.ws = ws;
        // 信令在 Cloudflare 边缘上，冷启动时握手可能要十几秒，给足时间
        const timer = setTimeout(() => reject(new Error("连接信令超时（检查网络）")), 30000);
        let hostTimer = null;

        ws.onopen = () => { /* 等 welcome */ };
        ws.onerror = () => { S.lastError = "信令连接失败"; };
        ws.onclose = () => {
          S.lastError = S.lastError || "信令已断开";
          S.connecting = false;
          emit();
        };
        ws.onmessage = async (ev) => {
          let msg;
          try { msg = JSON.parse(ev.data); } catch (e) { return; }
          clearTimeout(timer);
          if (msg.type === "welcome") {
            if (!msg.host) {
              // 教室电脑可能还没开 P2P：保持连接，等它上线（host-join）再继续
              S.lastError = "正在等待教室电脑上线…";
              emit();
              hostTimer = setTimeout(
                () => reject(new Error("教室电脑没有响应（主机名可能不对，或它没开 P2P）")),
                45000
              );
              return;
            }
            if (hostTimer) clearTimeout(hostTimer);
            resolve();
          } else if (msg.type === "host-join") {
            // 主机后上线：这里也要放行，否则第一次连会一直卡在「等待」
            if (hostTimer) clearTimeout(hostTimer);
            S.lastError = "";
            resolve();
          } else if (msg.type === "error") {
            S.lastError = msg.message || "信令拒绝";
            clearTimeout(timer);
            reject(new Error(S.lastError));
          } else if (msg.type === "offer") {
            await onOffer(msg);
          } else if (msg.type === "ice") {
            await onIce(msg);
          } else if (msg.type === "host-leave") {
            S.lastError = "教室电脑已离线";
            emit();
          } else if (msg.type === "pong") {
            /* 心跳 */
          }
        };
      });

      const tSignal = Date.now();
      // 等数据通道打开并完成 PIN
      await waitChannel(20000);
      const tChannel = Date.now();
      await rpc("auth.login", { pin: S.pin })
        .then(() => { S.authorized = true; })
        .catch((e) => { S.lastError = e.message || "PIN 不正确"; throw e; });
      const tAuth = Date.now();
      S.connecting = false;
      emit();
      S.timing = {
        signal: tSignal - t0,
        channel: tChannel - tSignal,
        auth: tAuth - tChannel,
        total: tAuth - t0,
      };
      console.log("[p2p] 连接耗时(ms)", S.timing);
      return status();
    } catch (e) {
      S.connecting = false;
      S.lastError = e.message || String(e);
      connUI.hide();
      reset();
      emit();
      throw e;
    }
  }

  function waitChannel(timeout) {
    if (S.dc && S.dc.readyState === "open") return Promise.resolve();
    return new Promise((resolve, reject) => {
      const started = Date.now();
      const tick = setInterval(() => {
        if (S.dc && S.dc.readyState === "open") { clearInterval(tick); resolve(); }
        else if (Date.now() - started > (timeout || 20000)) {
          clearInterval(tick);
          reject(new Error(S.lastError || "P2P 通道没有建立（网络打洞失败，换手机热点再试）"));
        }
      }, 100);
    });
  }

  async function onOffer(msg) {
    S.hostId = msg.from || S.hostId;
    if (!S.pc) {
      const iceServers = await fetchIce();
      S.pc = new RTCPeerConnection({ iceServers: iceServers });
      S.pc.ontrack = (e) => {
        const kind = e.track.kind === "audio" ? "audio" : "video";
        if (!S.tracks[kind].includes(e.track)) S.tracks[kind].push(e.track);
        S.stream = new MediaStream([...S.tracks.video, ...S.tracks.audio]);
        S.videoWaiters.splice(0).forEach((cb) => cb(S.stream));
        emit();
      };
      S.pc.ondatachannel = (e) => {
        S.dc = e.channel;
        S.dc.onopen = () => emit();
        S.dc.onclose = () => { S.authorized = false; emit(); };
        S.dc.onmessage = onChannel;
      };
      S.pc.onicecandidate = (e) => {
        if (e.candidate) {
          send({
            type: "ice",
            to: msg.from,
            candidate: {
              candidate: e.candidate.candidate,
              sdpMid: e.candidate.sdpMid,
              sdpMLineIndex: e.candidate.sdpMLineIndex,
            },
          });
        }
      };
      S.pc.onconnectionstatechange = () => {
        const st = S.pc.connectionState;
        if (st === "failed" || st === "closed") {
          S.lastError = "P2P 连接断开";
          emit();
        }
      };
    }
    await S.pc.setRemoteDescription({ type: "offer", sdp: msg.sdp.sdp });
    const answer = await S.pc.createAnswer();
    await S.pc.setLocalDescription(answer);
    send({ type: "answer", to: msg.from, sdp: { type: answer.type, sdp: answer.sdp } });
    S.hostId = msg.from || S.hostId;
  }

  async function onIce(msg) {
    if (!S.pc || !msg.candidate) return;
    try { await S.pc.addIceCandidate(msg.candidate); } catch (e) { /* 个别候选失败可忽略 */ }
  }

  function onChannel(ev) {
    let msg;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (msg.t === "rpc-res" && S.pending.has(msg.id)) {
      const p = S.pending.get(msg.id);
      S.pending.delete(msg.id);
      if (msg.ok) p.resolve(msg.data);
      else {
        const err = new Error(msg.error || "操作失败");
        err.code = msg.code || "error";
        p.reject(err);
      }
    }
  }

  function rpc(cmd, payload) {
    return new Promise((resolve, reject) => {
      if (!S.dc || S.dc.readyState !== "open") { reject(new Error("P2P 未连接")); return; }
      const id = ++S.seq;
      S.pending.set(id, { resolve: resolve, reject: reject });
      try {
        S.dc.send(JSON.stringify({ t: "rpc", id: id, cmd: cmd, payload: payload || {} }));
      } catch (e) {
        S.pending.delete(id);
        reject(e);
        return;
      }
      setTimeout(() => {
        if (S.pending.has(id)) {
          S.pending.delete(id);
          reject(new Error("命令超时：" + cmd));
        }
      }, 60000);
    });
  }

  let talkTracks = [];

  /** 对讲：把手机麦克风作为音频轨推给教室电脑，由电脑喇叭放出来。 */
  async function startTalk() {
    if (!S.pc) throw new Error("还没连上教室电脑");
    if (talkTracks.length) return true;
    const media = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    media.getAudioTracks().forEach((t) => {
      S.pc.addTrack(t, media);
      talkTracks.push(t);
    });
    // 自己发起一次重协商（浏览器加轨后不会自动跑到我们这套信令上）
    const offer = await S.pc.createOffer();
    await S.pc.setLocalDescription(offer);
    send({ type: "offer", to: S.hostId, sdp: { type: offer.type, sdp: offer.sdp } });
    return true;
  }

  function stopTalk() {
    talkTracks.forEach((t) => {
      try { t.stop(); } catch (e) { /* ignore */ }
      S.pc && S.pc.getSenders().forEach((snd) => {
        if (snd.track === t) { try { S.pc.removeTrack(snd); } catch (e) { /* ignore */ } }
      });
    });
    talkTracks = [];
  }

  function stream() { return S.stream; }

  /** 屏幕画面（第一条视频轨） */
  function screenStream() {
    const v = S.tracks.video;
    return v.length ? new MediaStream([v[0]]) : null;
  }

  /** 摄像头画面（后加进来的视频轨；没有就退回屏幕） */
  function cameraStream() {
    const v = S.tracks.video;
    if (v.length > 1) return new MediaStream(v.slice(1));
    return v.length ? new MediaStream([v[0]]) : null;
  }

  /** 教室麦克风的声音 */
  function audioStream() {
    return S.tracks.audio.length ? new MediaStream(S.tracks.audio) : null;
  }
  function isReady() { return !!(S.dc && S.dc.readyState === "open" && S.authorized); }
  function savedRoom() { return localStorage.getItem(LS_ROOM) || ""; }
  function savedPin() { return localStorage.getItem(LS_PIN) || ""; }
  function forget() {
    localStorage.removeItem(LS_ROOM);
    localStorage.removeItem(LS_PIN);
  }
  function onState(cb) { S.stateCbs.push(cb); }

  return {
    _pc: () => S.pc,
    connect, rpc, reset, stream, screenStream, cameraStream, audioStream, isReady, status, onState,
    savedRoom, savedPin, forget, waitVideo, startTalk, stopTalk,
  };
})();

// 挂到 window 上：cc.js 里用得到（直接写 P2P 也行，但这样更稳）
window.P2P = P2P;
