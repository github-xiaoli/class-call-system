/* 班级叫号器 v3 · 前端公共运行时
 *
 * 同一套页面跑在两种地方：
 *   1) 教室电脑本机/局域网（HTTP）—— CC.api 走 /api/rpc
 *   2) Cloudflare Pages 上的远端页（P2P）—— CC.api 走数据通道，命令格式完全一样
 *
 * 页面代码不需要关心走哪条路，所以叫号、名册、文件、远控的逻辑只写一遍。
 */
const CC = (() => {
  const LS_DEVICES = "cc_devices";   // 手机记住连过的教室电脑
  const SS_CHOSEN = "cc_device_ok";  // 本次浏览已经选过设备

  const state = {
    local: true,
    remote: !!window.CC_REMOTE,      // 由构建产物里的 config.js 决定
    loggedIn: true,
    pinRequired: true,
    version: "",
    connecting: false,
  };
  let sessionPromise = null;

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }

  function gotoLogin() {
    const next = encodeURIComponent(location.pathname + location.search);
    location.href = "/login?next=" + next;
  }

  /* --------------------------------------------------------------- 连接层 */
  async function session(force) {
    if (state.remote) {
      return { local: false, logged_in: true, pin_required: true, remote: true };
    }
    if (!force && sessionPromise) return sessionPromise;
    sessionPromise = fetch("/api/auth/session", { credentials: "same-origin" })
      .then((r) => r.json())
      .then((d) => {
        state.local = !!d.local;
        state.loggedIn = !!d.logged_in;
        state.pinRequired = !!d.pin_required;
        return d;
      })
      .catch(() => ({ local: false, logged_in: false }));
    return sessionPromise;
  }

  function devices() {
    try {
      const list = JSON.parse(localStorage.getItem(LS_DEVICES) || "[]");
      return Array.isArray(list) ? list.filter((d) => d && d.hostname) : [];
    } catch (e) { return []; }
  }

  function rememberDevice(hostname, name, code) {
    const list = devices().filter((d) => d.hostname !== hostname);
    list.unshift({ hostname: hostname, name: name || hostname, code: code || "",
                   ts: Date.now() });
    localStorage.setItem(LS_DEVICES, JSON.stringify(list.slice(0, 12)));
  }

  function forgetDevice(hostname) {
    const list = devices().filter((d) => d.hostname !== hostname);
    localStorage.setItem(LS_DEVICES, JSON.stringify(list));
  }

  /** 自动进入：只连过一台 + 记得 PIN → 直接进；否则交给选择框。 */
  async function remoteBoot() {
    if (!state.remote || !window.P2P) return false;
    if (P2P.isReady()) return true;
    if (sessionStorage.getItem(SS_CHOSEN) === "1") return P2P.isReady();
    const list = devices();
    const pin = P2P.savedPin();
    if (list.length === 1 && pin) {
      try {
        await P2P.connect(list[0].hostname, pin);
        sessionStorage.setItem(SS_CHOSEN, "1");
        toast("已连上 " + (list[0].name || list[0].hostname));
        return true;
      } catch (e) {
        /* 自动连失败就弹选择框 */
      }
    }
    return false;
  }

  async function ensureP2P() {
    if (!state.remote) return;
    if (window.P2P && P2P.isReady()) return;
    if (await remoteBoot()) return;
    await connectDialog();
    if (!P2P.isReady()) throw new Error("还没连上教室电脑");
  }

  /** 顶栏的「切换设备」：断开当前连接，重新选设备。 */
  async function switchDevice() {
    sessionStorage.removeItem(SS_CHOSEN);
    try {
      if (window.P2P) P2P.forget && P2P.forget();
    } catch (e) { /* 忽略 */ }
    location.reload();
  }

  async function api(cmd, payload) {
    if (state.remote) {
      await ensureP2P();
      return P2P.rpc(cmd, payload || {});
    }
    const res = await fetch("/api/rpc", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cmd: cmd, payload: payload || {} }),
    });
    let body = {};
    try { body = await res.json(); } catch (e) { body = {}; }
    if (res.status === 401 && body.need_login !== false) { gotoLogin(); throw new Error("需要登录"); }
    if (!res.ok || body.ok === false) {
      const err = new Error(body.error || ("请求失败（" + res.status + "）"));
      err.code = body.code || "error";
      err.status = res.status;
      err.data = body;
      throw err;
    }
    return body.data;
  }

  /* ----------------------------------------------------- P2P 连接对话框 */
  let dialogPromise = null;

  function connectDialog() {
    if (dialogPromise) return dialogPromise;
    dialogPromise = new Promise((resolve) => {
      const known = devices();
      const rows = known.map((d) => (
        '<div class="cc-dev-row" data-host="' + esc(d.hostname) + '">' +
        '<div class="cc-dev-main"><span class="cc-dev-name">' + esc(d.name || d.hostname) + "</span>" +
        '<button class="btn primary small cc-dev-go" data-host="' + esc(d.hostname) + '">连接</button></div>' +
        '<div class="cc-dev-meta"><span>识别码 ' + esc(d.code || "—") + "</span>" +
        "<span>主机名 " + esc(d.hostname) + "</span></div></div>"
      )).join("");

      const mask = document.createElement("div");
      mask.className = "modal-mask";
      mask.innerHTML =
        '<div class="modal" style="max-width:460px">' +
        '<div class="modal-head"><h3>连接教室电脑</h3></div>' +
        '<div class="modal-body">' +
        // 手动输入主机名
        '<div class="cc-row">' +
        '<span class="cc-row-label">手动输入主机名连接</span>' +
        '<input id="cc-host" maxlength="24" placeholder="例如 cc-1a2b3c" />' +
        '<button class="btn primary" id="cc-conn-go">连接</button>' +
        "</div>" +
        // 连过的设备
        (known.length ? '<div class="cc-sep"></div>' + rows : "") +
        // PIN
        '<div class="cc-row" style="margin-top:14px">' +
        '<span class="cc-row-label">PIN 码</span>' +
        '<input id="cc-pin" inputmode="numeric" maxlength="6" type="password" placeholder="6 位 PIN" />' +
        "</div>" +
        '<p class="hint" id="cc-conn-msg" style="min-height:20px;margin-top:8px"></p>' +
        '<p class="hint">主机名和 PIN 在教室电脑的「设置 → 内网服务」里；画面和文件只在手机与那台电脑之间直连，不经过服务器。</p>' +
        "</div></div>";
      document.body.appendChild(mask);

      const hostEl = mask.querySelector("#cc-host");
      const pinEl = mask.querySelector("#cc-pin");
      const msgEl = mask.querySelector("#cc-conn-msg");
      const goEl = mask.querySelector("#cc-conn-go");
      hostEl.value = (window.P2P && P2P.savedRoom()) || "";
      pinEl.value = (window.P2P && P2P.savedPin()) || "";

      const submit = async (hostname) => {
        const host = String(hostname || hostEl.value || "").trim();
        if (!host) { msgEl.textContent = "请填主机名"; return; }
        goEl.disabled = true;
        goEl.textContent = "连接中…";
        msgEl.textContent = "";
        try {
          await P2P.connect(host, pinEl.value, window.__CC_MODE || "screen");
          let name = host;
          let code = "";
          try {
            const st = await P2P.rpc("status");
            name = st.device_name || st.hostname || name;
            code = st.device_code || "";
          } catch (e) { /* 忽略 */ }
          rememberDevice(st_hostname(host), name, code);
          sessionStorage.setItem(SS_CHOSEN, "1");
          mask.remove();
          dialogPromise = null;
          toast("已连上 " + name);
          resolve(true);
        } catch (e) {
          msgEl.textContent = e.message || "连接失败";
          goEl.disabled = false;
          goEl.textContent = "连接";
        }
      };

      goEl.addEventListener("click", () => submit(hostEl.value));
      hostEl.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(hostEl.value); });
      pinEl.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(hostEl.value); });
      mask.querySelectorAll(".cc-dev-go").forEach((b) => {
        b.addEventListener("click", () => {
          hostEl.value = b.dataset.host;
          submit(b.dataset.host);
        });
      });
      setTimeout(() => (hostEl.value ? pinEl : hostEl).focus(), 100);
    });
    return dialogPromise;
  }

  /* ------------------------------------------------------------- 文件传输 */
  async function downloadFile(path, name) {
    if (!state.remote) {
      const a = document.createElement("a");
      a.href = "/api/fs/download?path=" + encodeURIComponent(path);
      a.download = name || "";
      document.body.appendChild(a);
      a.click();
      a.remove();
      return;
    }
    const CHUNK = 60000;
    let off = 0;
    let size = 0;
    let fileName = name || "download.bin";
    const parts = [];
    for (;;) {
      const d = await api("fs.read", { path: path, off: off, n: CHUNK });
      fileName = d.name || fileName;
      size = d.size;
      if (d.n > 0) {
        const bin = atob(d.data);
        const buf = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
        parts.push(buf);
        off += d.n;
      }
      if (d.eof) break;
    }
    const blob = new Blob(parts, { type: "application/octet-stream" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fileName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    toast("已下载 " + fileName + "（" + Math.round(size / 1024) + " KB）");
  }

  async function uploadFiles(dir, fileList, onProgress) {
    if (!state.remote) {
      const fd = new FormData();
      fd.append("path", dir);
      for (const f of fileList) fd.append("file", f, f.name);
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/fs/upload");
        xhr.upload.onprogress = (e) => {
          if (onProgress && e.lengthComputable) onProgress(e.loaded / e.total);
        };
        xhr.onload = () => {
          let d = {};
          try { d = JSON.parse(xhr.responseText); } catch (e) { d = {}; }
          if (xhr.status === 401) { gotoLogin(); reject(new Error("需要登录")); return; }
          if (xhr.status >= 400 || d.ok === false) { reject(new Error(d.error || "上传失败")); return; }
          resolve(d.data);
        };
        xhr.onerror = () => reject(new Error("上传中断"));
        xhr.send(fd);
      });
    }
    const CHUNK = 60000;
    const results = [];
    for (const file of fileList) {
      const buf = new Uint8Array(await file.arrayBuffer());
      let off = 0;
      while (off < buf.length || off === 0) {
        const slice = buf.subarray(off, off + CHUNK);
        let b64 = "";
        const bin = slice;
        const step = 8192;
        for (let i = 0; i < bin.length; i += step) {
          b64 += String.fromCharCode.apply(null, bin.subarray(i, i + step));
        }
        const eof = off + slice.length >= buf.length;
        await api("fs.write", {
          dir: dir,
          name: file.name,
          off: off,
          data: btoa(b64),
          eof: eof,
        });
        off += slice.length;
        if (onProgress) onProgress(off / Math.max(1, buf.length));
        if (eof) break;
      }
      results.push({ name: file.name, size: buf.length });
    }
    return { uploaded: results };
  }

  /* ------------------------------------------------------------- 屏幕观看 */
  function viewer(canvas) {
    if (state.remote) return remoteViewer(canvas);
    return httpViewer(canvas);
  }

  function httpViewer(canvas) {
    const ctx = canvas.getContext("2d");
    let timer = null, running = false;

    function tick() {
      if (!running) return;
      const img = new Image();
      img.onload = () => {
        if (canvas.width !== img.width || canvas.height !== img.height) {
          canvas.width = img.width; canvas.height = img.height;
        }
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        canvas.classList.remove("hidden");
        const hint = $("video-hint") || $("screen-hint");
        if (hint) hint.classList.add("hidden");
        if (running) timer = setTimeout(tick, 90);
      };
      img.onerror = () => { if (running) timer = setTimeout(tick, 600); };
      img.src = "/api/screen/shot?t=" + Date.now();
    }

    return {
      start() { running = true; tick(); },
      stop() { running = false; clearTimeout(timer); },
      get running() { return running; },
    };
  }

  function remoteViewer(canvas) {
    const ctx = canvas.getContext("2d");
    const video = document.createElement("video");
    video.autoplay = true;
    video.muted = true;
    video.playsInline = true;
    video.style.display = "none";
    document.body.appendChild(video);
    let running = false, raf = null;

    function attach() {
      const src = window.P2P && P2P.screenStream ? P2P.screenStream() : (window.P2P ? P2P.stream() : null);
      if (src && video.srcObject !== src) {
        video.srcObject = src;
        video.play().catch(() => {});
      }
    }

    function loop() {
      if (!running) return;
      attach();
      if (video.videoWidth) {
        if (canvas.width !== video.videoWidth || canvas.height !== video.videoHeight) {
          canvas.width = video.videoWidth;
          canvas.height = video.videoHeight;
        }
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        canvas.classList.remove("hidden");
        const hint = $("video-hint") || $("screen-hint");
        if (hint) hint.classList.add("hidden");
      }
      raf = requestAnimationFrame(loop);
    }

    return {
      start() { running = true; loop(); },
      stop() {
        running = false;
        if (raf) cancelAnimationFrame(raf);
        video.srcObject = null;
        video.remove();
      },
      get running() { return running; },
    };
  }

  /* ------------------------------------------------------------------ toast */
  let toastTimer = null;
  function toast(msg, kind) {
    let el = $("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      el.className = "toast hidden";
      document.body.appendChild(el);
    }
    el.textContent = String(msg || "");
    el.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "toast hidden"; }, 2800);
  }

  /* -------------------------------------------------------------------- 杂项 */
  function fmtCount(n) { return (n || 0).toLocaleString("zh-CN"); }

  /** 云端还没登记这台电脑 → 顶部固定警告条（图省事，所有页面都能看到） */
  function deviceWarning(registered) {
    const exists = document.getElementById("cc-dev-warn");
    if (registered) {
      if (exists) exists.remove();
      return;
    }
    if (exists || state.remote) return;
    const bar = document.createElement("div");
    bar.id = "cc-dev-warn";
    bar.style.cssText = "position:fixed;left:0;right:0;top:0;z-index:90;background:#fef2f2;"
      + "border-bottom:1px solid #f2d3d3;color:#b3261e;font:13px/1.5 'Microsoft YaHei',system-ui;"
      + "padding:8px 12px;display:flex;gap:10px;align-items:center;justify-content:center;"
      + "box-shadow:0 2px 8px rgba(20,40,90,.12)";
    bar.innerHTML = '<span>⚠️ 服务器上还没有这台电脑的设备记录，校外手机暂时连不上。</span>'
      + '<button id="cc-dev-warn-go" class="btn danger small">去设备管理</button>'
      + '<button id="cc-dev-warn-x" class="btn ghost small">知道了</button>';
    document.body.appendChild(bar);
    document.body.style.paddingTop = "44px";
    const go = document.getElementById("cc-dev-warn-go");
    if (go) go.addEventListener("click", () => { if (window.ccGo) ccGo("devices"); else location.href = "/devices"; });
    const x = document.getElementById("cc-dev-warn-x");
    if (x) x.addEventListener("click", () => {
      bar.remove();
      document.body.style.paddingTop = "";
    });
  }

  async function fillDrawer() {
    try {
      const s = await api("status");
      const urlEl = $("drawer-lan-url");
      if (urlEl) {
        if (state.remote) urlEl.textContent = "P2P 直连";
        else {
          const host = (s.lan_ips && s.lan_ips[0]) || "127.0.0.1";
          urlEl.innerHTML = '<a href="http://' + esc(host) + ":" + s.port + '/" target="_blank">http://'
            + esc(host) + ":" + s.port + "/</a>";
        }
      }
      const roomEl = $("drawer-room");
      if (roomEl) roomEl.textContent = s.hostname || "—";
      const pinEl = $("drawer-pin");
      if (pinEl) {
        if (state.remote) pinEl.textContent = "已连接";
        else if (state.local) {
          const p = await api("pin.status");
          pinEl.textContent = p.pin || "—";
        } else pinEl.textContent = "已登录";
      }
      const tn = $("teacher-name");
      if (tn && !tn.value) tn.value = s.teacher || "";
      deviceWarning(s.device_registered !== false);
      return s;
    } catch (e) { return null; }
  }

  function st_hostname(v) {
    return String(v || "").trim().toLowerCase();
  }

  /** 远端页面顶部固定一个「切换设备」按钮 */
  function mountSwitchButton() {
    if (!state.remote || document.getElementById("cc-switch-dev")) return;
    const btn = document.createElement("button");
    btn.id = "cc-switch-dev";
    btn.textContent = "切换设备";
    btn.style.cssText = "position:fixed;right:12px;bottom:14px;z-index:80;border:0;border-radius:999px;"
      + "background:#2a5bd7;color:#fff;font:14px/1 'Microsoft YaHei',system-ui;padding:11px 18px;"
      + "box-shadow:0 6px 18px rgba(20,40,90,.28);cursor:pointer;";
    btn.addEventListener("click", switchDevice);
    document.body.appendChild(btn);
  }

  // 远端页面：标记 body 为 remote-mode（本机专用入口按 CSS 隐藏）
  if (state.remote) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => document.body.classList.add("remote-mode"));
    } else {
      document.body.classList.add("remote-mode");
    }
  }

  // 远端页面加载后挂上「切换设备」按钮
  if (state.remote) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", mountSwitchButton);
    } else {
      mountSwitchButton();
    }
  }

  return {
    state, $, esc, api, session, toast, viewer, fmtCount, fillDrawer, gotoLogin,
    remoteBoot,
    deviceWarning,
    downloadFile, uploadFiles, connectDialog, switchDevice, devices, rememberDevice,
    forgetDevice, mountSwitchButton, st_hostname,
  };
})();
