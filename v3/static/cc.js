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
    // 按用户要求：不管记住几台设备，都让用户自己选一次（PIN 会自动带出来）
    return false;
  }


  let promptDismissed = false;   // 用户关过一次连接框 → 不再自动弹，避免每次切页都卡在弹窗上

  async function ensureP2P() {
    if (!state.remote) return;
    if (window.P2P && P2P.isReady()) return;
    if (await remoteBoot()) return;
    if (promptDismissed) {
      throw new Error("还没连接教室电脑，点右下角「切换设备」重新连接");
    }
    await connectDialog();
    if (!P2P.isReady()) {
      promptDismissed = true;
      throw new Error("还没连上教室电脑，点右下角「切换设备」重新连接");
    }
    promptDismissed = false;
    armAutoReconnect();
  }

  /** 顶栏的「切换设备」：断开当前连接，重新选设备。
   *  以前这里 location.reload()，整页重载会闪一下、还要重建 P2P；
   *  现在改成软清理 + 只重画当前页面。 */
  async function switchDevice() {
    sessionStorage.removeItem(SS_CHOSEN);
    try {
      if (window.P2P && P2P.forget) P2P.forget();
      if (window.P2P && P2P.reset) { try { P2P.reset(true); } catch (e) { /* 忽略 */ } }
    } catch (e) { /* 忽略 */ }
    const page = (document.body.dataset.page || "index");
    if (window.navigate) {
      navigate(page, false);
    }
    setTimeout(() => { try { connectDialog(); } catch (e) { /* 忽略 */ } }, 60);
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

  /** 记住某台设备的 PIN（按主机名分开存） */
  function pinFor(host) {
    try { return localStorage.getItem("cc_pin_" + host) || ""; } catch (e) { return ""; }
  }

  function rememberPin(host, pin) {
    try {
      if (pin) localStorage.setItem("cc_pin_" + host, pin);
      localStorage.setItem("cc_p2p_pin", pin || "");
      localStorage.setItem("cc_p2p_room", host || "");
    } catch (e) { /* 忽略 */ }
  }

  /**
   * 连接对话框：
   *  标题行右上角「+ 添加设备」→ 弹出表单填「主机名 + PIN」；
   *  下面只列连过的设备，点「连接」即可；若这台设备没存过 PIN，再问一次 PIN。
   */
  function connectDialog() {
    if (dialogPromise) return dialogPromise;
    dialogPromise = new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "modal-mask";
      mask.innerHTML =
        '<div class="modal" style="max-width:460px">' +
        '<div class="modal-head" style="display:flex;align-items:center;gap:10px">' +
        "<h3 style=\"flex:1\">连接教室电脑</h3>" +
        '<button class="btn primary small" id="cc-add-dev">＋ 添加设备</button>' +
        '<button class="cc-dlg-close" id="cc-dlg-close" title="关闭" aria-label="关闭">×</button>' +
        "</div>" +
        '<div class="modal-body" id="cc-dlg-body"></div>' +
        "</div>";
      document.body.appendChild(mask);

      const body = mask.querySelector("#cc-dlg-body");
      const msg = (text, bad) => {
        const el = body.querySelector(".cc-dlg-msg");
        if (!el) return;
        el.textContent = text || "";
        el.style.color = bad ? "#b3261e" : "#7b869c";
      };

      const finish = (name) => {
        promptDismissed = false;
        sessionStorage.setItem(SS_CHOSEN, "1");
        mask.remove();
        dialogPromise = null;
        toast("已连上 " + name);
        resolve(true);
      };

      async function connectTo(host, pin) {
        msg("正在连接 " + host + " …");
        try {
          await P2P.connect(host, pin, window.__CC_MODE || "screen");
          let name = host;
          let code = "";
          try {
            const st = await P2P.rpc("status");
            name = st.device_name || st.hostname || name;
            code = st.device_code || "";
          } catch (e) { /* 忽略 */ }
          rememberPin(host, pin);
          rememberDevice(st_hostname(host), name, code);
          finish(name);
        } catch (e) {
          msg(e.message || "连接失败", true);
        }
      }

      function renderList() {
        const known = devices();
        const rows = known.map((d) => (
          '<div class="cc-dev-row" data-host="' + esc(d.hostname) + '">' +
          '<div class="cc-dev-main"><span class="cc-dev-name">' + esc(d.name || d.hostname) + "</span>" +
          '<span class="cc-dev-ops">' +
          '<button class="btn ghost small cc-dev-del" data-host="' + esc(d.hostname) + '" title="删除这台设备">删除</button>' +
          '<button class="btn primary small cc-dev-go" data-host="' + esc(d.hostname) + '">连接</button>' +
          "</span></div>" +
          '<div class="cc-dev-meta"><span>识别码 ' + esc(d.code || "—") + "</span>" +
          "<span>主机名 " + esc(d.hostname) + "</span></div></div>"
        )).join("");

        body.innerHTML =
          (known.length ? rows : '<p class="hint">还没有添加过设备，点右上角「＋ 添加设备」，'
            + "填教室电脑的主机名和 PIN 就行。</p>") +
          '<p class="hint cc-dlg-msg" style="min-height:20px;margin-top:10px"></p>' +
          '<p class="hint">主机名和 PIN 在教室电脑的「设置 → 内网服务」里；画面和文件只在手机与那台电脑之间直连。</p>';

        body.querySelectorAll(".cc-dev-go").forEach((b) => {
          b.addEventListener("click", () => {
            const host = b.dataset.host;
            const pin = pinFor(host) || P2P.savedPin();
            if (pin) connectTo(host, pin);
            else renderPin(host);
          });
        });
        body.querySelectorAll(".cc-dev-del").forEach((b) => {
          b.addEventListener("click", (ev) => {
            ev.stopPropagation();
            const host = b.dataset.host;
            if (!confirm("从列表里删除设备「" + host + "」？\n（只是这台手机不再记住它，教室电脑和云端登记不受影响）")) return;
            forgetDevice(host);
            try { localStorage.removeItem("cc_pin_" + host); } catch (e) { /* 忽略 */ }
            renderList();
          });
        });
      }

      function renderPin(host) {
        body.innerHTML =
          '<p class="hint" style="margin-bottom:8px">连接 <b>' + esc(host) + "</b> 需要 PIN 码</p>" +
          '<div class="cc-row"><span class="cc-row-label">PIN 码</span>' +
          '<input id="cc-pin" inputmode="numeric" maxlength="6" type="password" placeholder="6 位 PIN" /></div>' +
          '<p class="hint cc-dlg-msg" style="min-height:20px;margin-top:8px"></p>' +
          '<div class="row" style="display:flex;gap:10px;margin-top:6px">' +
          '<button class="btn primary" id="cc-pin-go">连接</button>' +
          '<button class="btn ghost" id="cc-pin-back">返回</button></div>';
        const pinEl = body.querySelector("#cc-pin");
        pinEl.focus();
        const go = () => {
          const pin = String(pinEl.value || "").trim();
          if (pin.length < 4) { msg("PIN 位数不对", true); return; }
          connectTo(host, pin);
        };
        body.querySelector("#cc-pin-go").addEventListener("click", go);
        pinEl.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
        body.querySelector("#cc-pin-back").addEventListener("click", renderList);
      }

      function renderForm() {
        body.innerHTML =
          '<div class="cc-field"><label>主机名</label>' +
          '<input id="cc-add-host" maxlength="24" placeholder="例如 cc-1a2b3c" /></div>' +
          '<div class="cc-field"><label>PIN 码</label>' +
          '<input id="cc-add-pin" inputmode="numeric" maxlength="6" type="password" placeholder="6 位数字" /></div>' +
          '<div class="cc-field"><label>设备名（可选）</label>' +
          '<input id="cc-add-name" maxlength="24" placeholder="例如 三年二班教室电脑" /></div>' +
          '<p class="hint cc-dlg-msg" style="min-height:20px;margin-top:8px"></p>' +
          '<div style="display:flex;gap:10px;margin-top:6px">' +
          '<button class="btn primary" id="cc-add-go">保存并连接</button>' +
          '<button class="btn ghost" id="cc-add-cancel">取消</button></div>';

        const hostEl = body.querySelector("#cc-add-host");
        const pinEl = body.querySelector("#cc-add-pin");
        const nameEl = body.querySelector("#cc-add-name");
        // 预填上次用过的（切换设备时方便）
        hostEl.value = P2P.savedRoom() || "";
        pinEl.value = P2P.savedPin() || "";
        hostEl.focus();

        const go = async () => {
          const host = st_hostname(hostEl.value);
          const pin = String(pinEl.value || "").trim();
          const name = String(nameEl.value || "").trim();
          if (!host) { msg("请填主机名", true); return; }
          if (pin.length < 4) { msg("请填 6 位 PIN", true); return; }
          rememberDevice(host, name || host, "");
          await connectTo(host, pin);
        };
        body.querySelector("#cc-add-go").addEventListener("click", go);
        body.querySelector("#cc-add-cancel").addEventListener("click", renderList);
        [hostEl, pinEl, nameEl].forEach((el) => {
          el.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
        });
      }

      const close = () => {
        mask.remove();
        dialogPromise = null;
        promptDismissed = true;
        resolve(false);
      };
      mask.querySelector("#cc-dlg-close").addEventListener("click", close);
      mask.addEventListener("click", (e) => { if (e.target === mask) close(); });

      mask.querySelector("#cc-add-dev").addEventListener("click", renderForm);
      renderList();
      if (!devices().length) renderForm();      // 第一次用：直接给表单
    });
    return dialogPromise;
  }

  /* ------------------------------------------------------------- 文件传输 */
  async function downloadFile(path, name) {
    if (!state.remote) {
      const a = document.createElement("a");
      a.href = "/api/fs/download?path=" + encodeURIComponent(path)
        + (name ? "&name=" + encodeURIComponent(name) : "");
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
    const sizeText = size < 1024 ? size + " B"
      : size < 1024 * 1024 ? (size / 1024).toFixed(1) + " KB"
      : (size / 1024 / 1024).toFixed(1) + " MB";
    toast("已下载 " + fileName + "（" + sizeText + "）");
  }

  async function uploadFiles(dir, fileList, onProgress) {
    // 文件夹上传时浏览器会给出 webkitRelativePath（如 "资料/a/b.txt"），
    // 走分块接口才能保留目录结构；单文件仍走一次性上传（更快）。
    const hasRel = Array.from(fileList).some((f) => f.webkitRelativePath);
    if (!state.remote && !hasRel) {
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
        const relName = file.webkitRelativePath || file.name;
        await api("fs.write", {
          dir: dir,
          name: relName,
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
    // 画面走「数据通道 + JPEG 快照」：实测比视频轨稳（视频轨在部分分辨率下不出帧）
    const ctx = canvas.getContext("2d");
    let running = false, timer = null;
    const img = new Image();

    img.onload = () => {
      if (!running) return;
      if (canvas.width !== img.width || canvas.height !== img.height) {
        canvas.width = img.width;
        canvas.height = img.height;
      }
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      canvas.classList.remove("hidden");
      const hint = $("screen-hint");
      if (hint) hint.classList.add("hidden");
    };

    async function tick() {
      if (!running) return;
      try {
        const d = await api("screen.snapshot", {});
        img.src = "data:image/jpeg;base64," + d.data;
        const st = $("screen-status");
        if (st) st.textContent = "被控屏幕 " + d.w + " × " + d.h;
      } catch (e) { /* 网络抖动时跳过这一帧 */ }
      if (running) timer = setTimeout(tick, 110);
    }

    return {
      start() { running = true; tick(); },
      stop() { running = false; clearTimeout(timer); },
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
