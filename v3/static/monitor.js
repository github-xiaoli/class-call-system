/* 班级监控：看摄像头 + 听声音 + 对讲
 * 本机/局域网（HTTP）→ 轮询 JPEG 快照；
 * 校外（P2P）→ 摄像头/麦克风在「连接时声明」成媒体轨道，对讲走手机上行音频轨。
 */
(() => {
  const { $, api, toast, state } = CC;
  let timer = null;
  let running = false;
  let attachTimer = null;

  window.__CC_MODE = "camera";   // 告诉连接对话框：这次要摄像头 + 麦克风

  async function loadCameras(refresh) {
    try {
      const d = await api("cameras.list", { refresh: !!refresh });
      const sel = $("cam-select");
      sel.innerHTML = "";
      (d.cameras || []).forEach((c) => {
        const o = document.createElement("option");
        o.value = String(c.index);
        o.textContent = c.name + "（#" + c.index + "）";
        sel.appendChild(o);
      });
      sel.value = String(d.index || 0);
      $("cam-quality").value = d.quality || "standard";
      $("cam-fps").value = String(d.fps || 15);
      if (state.remote) {
        $("talk-status").textContent = "对讲：手机说话 → 教室电脑音箱出声，电脑端会出现红色提示条。";
      }
    } catch (e) { toast("读不到摄像头列表：" + e.message); }
  }

  async function saveOptions() {
    try {
      await api("camera.set", {
        index: parseInt($("cam-select").value, 10) || 0,
        quality: $("cam-quality").value,
        fps: parseInt($("cam-fps").value, 10) || 15,
      });
    } catch (e) { /* 远端不允许改本机配置时忽略 */ }
  }

  /* ---------------------------------------------------------------- 本机看 */
  function startHttp() {
    const canvas = $("cam-canvas");
    const ctx = canvas.getContext("2d");
    const img = new Image();
    const loop = async () => {
      if (!running) return;
      try {
        const d = await api("camera.snapshot");
        img.onload = () => {
          if (canvas.width !== img.width || canvas.height !== img.height) {
            canvas.width = img.width;
            canvas.height = img.height;
          }
          ctx.drawImage(img, 0, 0);
          canvas.classList.remove("hidden");
          $("cam-hint").classList.add("hidden");
        };
        img.src = "data:image/jpeg;base64," + d.data;
        $("cam-status").textContent = "画面 " + d.w + " × " + d.h;
      } catch (e) {
        $("cam-status").textContent = "读取失败：" + e.message;
      }
      const fps = parseInt($("cam-fps").value, 10) || 15;
      timer = setTimeout(loop, Math.max(80, Math.round(1000 / fps)));
    };
    loop();
  }

  /* -------------------------------------------------------------- 远端看 */
  function attachRemote() {
    const video = $("cam");
    const stream = window.P2P && P2P.cameraStream ? P2P.cameraStream() : null;
    if (!stream) return false;
    if (video.srcObject !== stream) {
      video.srcObject = stream;
      video.muted = true;            // 先静音，保证自动播放不被浏览器拦
      video.volume = 1;
    }
    const p = video.play();
    if (p && p.catch) p.catch(() => {});
    video.classList.remove("hidden");
    $("cam-hint").classList.add("hidden");
    return video.videoWidth > 0;
  }

  async function startRemote() {
    const p2p = window.P2P;
    if (!p2p) { toast("P2P 模块没加载"); return; }
    // 需要「摄像头模式」的连接；如果没有就重连一次（连接时声明媒体，最稳）
    if (!p2p.isReady() || p2p.status().mode !== "camera") {
      $("cam-status").textContent = "正在建立 P2P 连接…";
      p2p.reset();
      await p2p.connect(p2p.savedRoom(), p2p.savedPin(), "camera");
    }
    attachRemote();
    clearInterval(attachTimer);
    let tries = 0;
    attachTimer = setInterval(() => {
      const ok = attachRemote();
      if (ok) {
        $("cam-status").textContent = "通过 P2P 直连观看（画面与声音都不经过服务器）";
        clearInterval(attachTimer);
      }
      if (++tries > 60) {
        clearInterval(attachTimer);
        $("cam-status").textContent = "没收到画面：摄像头可能被占用，或网络打洞失败";
      }
    }, 250);
  }

  async function start() {
    if (running) return;
    running = true;
    $("btn-start").classList.add("hidden");
    $("btn-stop").classList.remove("hidden");
    await saveOptions();
    if (state.remote) {
      try {
        await startRemote();
      } catch (e) {
        toast("连接失败：" + e.message);
        running = false;
        $("btn-start").classList.remove("hidden");
        $("btn-stop").classList.add("hidden");
      }
    } else {
      startHttp();
    }
  }

  async function stop() {
    running = false;
    clearTimeout(timer);
    clearInterval(attachTimer);
    if (state.remote) {
      const video = $("cam");
      video.srcObject = null;
      video.classList.add("hidden");
    } else {
      $("cam-canvas").classList.add("hidden");
    }
    $("cam-hint").classList.remove("hidden");
    $("cam-hint").textContent = "已停止";
    $("cam-status").textContent = "";
    $("btn-start").classList.remove("hidden");
    $("btn-stop").classList.add("hidden");
  }

  /* ------------------------------------------------------------------ 声音 */
  async function listen() {
    if (!state.remote) { toast("「听声音」要在手机/校外浏览器上用"); return; }
    const v = $("cam");
    if (!v.srcObject) attachRemote();
    const au = window.P2P ? P2P.audioStream() : null;
    if (v.srcObject && au) {
      au.getAudioTracks().forEach((t) => {
        if (!v.srcObject.getAudioTracks().includes(t)) v.srcObject.addTrack(t);
      });
    }
    v.muted = false;                 // 这次是用户点的按钮，解除静音不会被拦
    v.volume = 1;
    await v.play().catch(() => {});
    $("talk-status").textContent = v.muted ? "静音中" : "正在听教室里的声音";
  }

  async function startTalk() {
    if (!state.remote) { toast("对讲要在手机/校外浏览器上用"); return; }
    try {
      await P2P.startTalk();
      $("btn-talk-stop").classList.remove("hidden");
      $("btn-talk").classList.add("hidden");
      $("talk-status").textContent = "对讲中：教室电脑音箱会出声，说完点「结束对讲」。";
    } catch (e) {
      toast("打不开麦克风：" + e.message);
    }
  }

  async function stopTalk() {
    try { P2P.stopTalk(); } catch (e) { /* ignore */ }
    $("btn-talk-stop").classList.add("hidden");
    $("btn-talk").classList.remove("hidden");
    $("talk-status").textContent = "已结束对讲。";
  }

  document.addEventListener("DOMContentLoaded", async () => {
    await CC.session();
    CC.mountSwitchButton();
    await loadCameras(false);
    $("btn-start").addEventListener("click", start);
    $("btn-stop").addEventListener("click", stop);
    $("btn-listen").addEventListener("click", listen);
    $("btn-talk").addEventListener("click", startTalk);
    $("btn-talk-stop").addEventListener("click", stopTalk);
    $("cam-select").addEventListener("change", saveOptions);
    $("cam-quality").addEventListener("change", saveOptions);
    $("cam-fps").addEventListener("change", saveOptions);
    window.addEventListener("beforeunload", () => {
      running = false;
      clearTimeout(timer);
      clearInterval(attachTimer);
      if (window.P2P) { try { P2P.stopTalk(); } catch (e) { /* ignore */ } }
    });
    CC.fillDrawer();
  });
})();
