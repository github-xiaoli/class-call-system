/* 设置页：个性化 / 内网服务 / 监控和远控 */
(() => {
  const { $, api, toast, esc } = CC;
  let cfg = {};
  let local = false;

  function collect(keys) {
    const patch = {};
    keys.forEach((k) => {
      const el = $(k.id);
      if (!el) return;
      if (el.type === "checkbox") patch[k.key] = el.checked;
      else if (el.type === "number") patch[k.key] = parseInt(el.value, 10) || 0;
      else patch[k.key] = el.value;
    });
    return patch;
  }

  const PERSONAL = [
    { id: "set-phrase", key: "phrase" },
    { id: "set-play-count", key: "play_count" },
    { id: "set-tts-engine", key: "tts_engine" },
    { id: "set-tts-voice", key: "tts_voice" },
    { id: "set-tts-rate", key: "tts_rate" },
    { id: "set-prompt-enabled", key: "prompt_enabled" },
    { id: "set-prompt-sound", key: "prompt_sound" },
    { id: "set-volume-enabled", key: "volume_enabled" },
    { id: "set-volume", key: "volume" },
    { id: "set-dup", key: "duplicate_minutes" },
  ];
  const NETWORK = [
    { id: "set-port", key: "port" },
    { id: "set-pin-required", key: "pin_required_lan" },
    { id: "set-p2p-enabled", key: "p2p_enabled" },
    { id: "set-signal-url", key: "signal_url" },
    { id: "set-remote-url", key: "remote_url" },
  ];
  const CONTROL = [
    { id: "set-monitor-quality", key: "monitor_quality" },
    { id: "set-gesture", key: "gesture" },
    { id: "set-remote-touch", key: "remote_touch" },
  ];

  function previewPhrase() {
    const tpl = $("set-phrase").value || "";
    const text = tpl
      .replace(/%number%/g, "12")
      .replace(/%name%/g, "张三")
      .replace(/%note%/g, "，带上作业")
      .replace(/%teacher%/g, cfg.teacher || "王老师");
    $("phrase-preview").textContent = text;
  }

  function fill() {
    $("set-phrase").value = cfg.phrase || "";
    $("set-play-count").value = cfg.play_count || 1;
    $("set-tts-engine").value = cfg.tts_engine || "auto";
    $("set-tts-rate").value = cfg.tts_rate || 0;
    $("set-prompt-enabled").checked = !!cfg.prompt_enabled;
    $("set-prompt-sound").value = cfg.prompt_sound || "beep";
    $("set-volume-enabled").checked = !!cfg.volume_enabled;
    $("set-volume").value = cfg.volume || 100;
    $("set-dup").value = String(cfg.duplicate_minutes == null ? 5 : cfg.duplicate_minutes);
    if ($("set-tts-voice")) $("set-tts-voice").value = cfg.tts_voice || "zh-CN-XiaoxiaoNeural";
    if ($("set-port")) $("set-port").value = cfg.port || 8848;
    if ($("set-pin-required")) $("set-pin-required").checked = !!cfg.pin_required_lan;
    if ($("set-p2p-enabled")) $("set-p2p-enabled").checked = !!cfg.p2p_enabled;
    if ($("set-signal-url")) $("set-signal-url").value = cfg.signal_url || "";
    if ($("set-remote-url")) $("set-remote-url").value = cfg.remote_url || "";
    if ($("set-monitor-quality")) $("set-monitor-quality").value = cfg.monitor_quality || "standard";
    if ($("set-gesture")) $("set-gesture").value = cfg.gesture || "zoom_scroll";
    if ($("set-remote-touch")) $("set-remote-touch").value = cfg.remote_touch || "auto";
    previewPhrase();
  }

  async function save(patch, keys) {
    try {
      const d = await api("settings.set", patch);
      cfg = d.config;
      toast("已保存" + (patch.port ? "，端口改动重启后生效" : ""));
      if (keys) fill();
    } catch (e) { toast("保存失败：" + e.message); }
  }

  async function loadNetwork() {
    const st = await api("status");
    $("net-local").textContent = "http://127.0.0.1:" + st.port + "/";
    $("net-lan").innerHTML = (st.lan_ips || []).length
      ? st.lan_ips.map((ip) => '<a href="http://' + esc(ip) + ":" + st.port + '/" target="_blank">http://'
          + esc(ip) + ":" + st.port + "/</a>").join("　")
      : "没有检测到局域网地址（可能没连 Wi-Fi/网线）";
    if (local) {
      const p = await api("pin.status");
      $("net-pin").textContent = p.pin || "—";
      if ($("net-admin")) {
        try {
          const a = await api("admin.status");
          $("net-admin").textContent = a.password || "—";
        } catch (e) { $("net-admin").textContent = "—"; }
      }
      const box = $("pin-blocked-box");
      if (box) box.classList.toggle("hidden", !p.blocked);
    } else {
      $("net-pin").textContent = "已登录（PIN 只在本机显示）";
    }
    $("net-room").textContent = st.hostname || "—";
    if ($("net-code")) $("net-code").textContent = st.device_code || "—";
    if ($("net-remote-url")) {
      const ru = cfg.remote_url || "";
      $("net-remote-url").innerHTML = ru
        ? '<a href="' + esc(ru) + '" target="_blank">' + esc(ru) + "</a>（手机打开它，输连接码 + PIN）"
        : "未设置";
    }
    try {
      const ps = await api("p2p.status");
      $("p2p-state").textContent = ps.enabled
        ? "P2P " + (ps.connected ? "在线" : (ps.error ? "启动失败：" + ps.error : "等待手机接入"))
        : "P2P 未启用";
      $("btn-p2p-toggle").textContent = ps.enabled ? "停止 P2P" : "启动 P2P";
      $("btn-p2p-toggle").dataset.on = ps.enabled ? "1" : "";
    } catch (e) { /* 未实现时忽略 */ }
    try {
      const au = await api("app.autostart");
      $("set-autostart").checked = !!au.enabled;
    } catch (e) { $("set-autostart").checked = !!cfg.autostart; }
    $("set-autostart").disabled = !local;
  }

  function bind() {
    $("set-phrase").addEventListener("input", previewPhrase);
    if ($("btn-save-personal")) {
      $("btn-save-personal").addEventListener("click", () => {
        const patch = collect(PERSONAL);
        save(patch, true);
      });
    }
    if ($("set-sound-file")) {
      $("set-sound-file").addEventListener("change", async (e) => {
        const f = e.target.files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append("file", f);
        try {
          const d = await CC.upload("/api/sound/upload", fd);
          cfg = d.config;
          toast("提示音已上传并启用为自定义");
          fill();
        } catch (err) { toast("上传失败：" + err.message); }
      });
    }
    if ($("btn-save-network")) {
      $("btn-save-network").addEventListener("click", () => save(collect(NETWORK), true));
    }
    if ($("set-autostart")) {
      $("set-autostart").addEventListener("change", async (e) => {
        try {
          const r = await api("app.autostart", { enable: e.target.checked });
          toast(r.enabled ? "已设置开机自启" : "已取消开机自启");
        } catch (err) {
          e.target.checked = !e.target.checked;
          toast(err.message);
        }
      });
    }
    if ($("btn-set-pin")) {      $("btn-set-pin").addEventListener("click", async () => {
        const pin = ($("set-new-pin").value || "").trim();
        if (!/^\d{6}$/.test(pin)) { toast("PIN 必须是 6 位数字"); return; }
        try {
          const d = await api("pin.set", { pin });
          $("net-pin").textContent = d.pin;
          $("set-new-pin").value = "";
          toast("PIN 已更新");
        } catch (e) { toast(e.message); }
      });
    }
    if ($("btn-regen-pin")) {
      $("btn-regen-pin").addEventListener("click", async () => {
        if (!confirm("重新生成后，已经登录的手机需要重新输 PIN，继续吗？")) return;
        try {
          const d = await api("pin.regen");
          $("net-pin").textContent = d.pin;
          toast("新 PIN：" + d.pin);
        } catch (e) { toast(e.message); }
      });
    }
    if ($("net-admin")) {
      $("net-admin").style.cursor = "pointer";
      $("net-admin").title = "点击修改管理密码";
      $("net-admin").addEventListener("click", async () => {
        const pw = prompt("新的管理密码（至少 6 位）");
        if (!pw) return;
        try {
          const d = await api("admin.set", { password: pw });
          $("net-admin").textContent = d.password;
          toast("管理密码已更新");
        } catch (e) { toast(e.message); }
      });
    }
    if ($("btn-identity")) {
      $("btn-identity").addEventListener("click", () => {
        // 本机导出：直接下载 txt（识别码 / 主机名 / PIN / 地址）
        const a = document.createElement("a");
        a.href = "/api/identity.txt";
        a.download = "班级叫号器-设备信息.txt";
        document.body.appendChild(a);
        a.click();
        a.remove();
      });
    }
    if ($("btn-copy-code")) {
      $("btn-copy-code").addEventListener("click", async () => {
        const code = ($("net-code") || {}).textContent || "";
        try {
          await navigator.clipboard.writeText(code);
          toast("识别码已复制：" + code);
        } catch (e) {
          prompt("复制下面的识别码", code);
        }
      });
    }
    if ($("btn-unblock")) {
      $("btn-unblock").addEventListener("click", async () => {
        try {
          const st = await api("pin.unblock");
          toast("已重新开启，新 PIN：" + (st.new_pin || "—"));
          $("net-pin").textContent = st.new_pin || "—";
          $("pin-blocked-box").classList.add("hidden");
        } catch (e) { toast(e.message); }
      });
    }
    if ($("btn-p2p-toggle")) {
      $("btn-p2p-toggle").addEventListener("click", async () => {
        const on = $("btn-p2p-toggle").dataset.on === "1";
        try {
          await api(on ? "p2p.stop" : "p2p.start");
          toast(on ? "P2P 已停止" : "P2P 已启动");
          await loadNetwork();
        } catch (e) { toast(e.message); }
      });
    }
    bindUpdate();
    if ($("btn-save-control")) {
      $("btn-save-control").addEventListener("click", () => save(collect(CONTROL), true));
    }
  }

  /* ---------------------------------------------------------------- 升级 */
  let upTimer = null;

  function renderUpdate(st) {
    if (!st) return;
    if ($("up-version")) $("up-version").textContent = st.version || st.current || "—";
    if ($("up-channel") && st.channel) $("up-channel").value = st.channel;
    const phase = st.phase || "idle";
    const tips = {
      idle: "点「检查更新」看看有没有新版本。",
      checking: "正在检查更新…",
      found: "发现新版本 " + ((st.latest && st.latest.version) || "?"),
      uptodate: "已经是最新版本。",
      downloading: st.detail || "正在下载…",
      installing: "正在安装…",
      done: st.detail || "升级完成，正在重启…",
      error: st.error || "出错了",
    };
    if ($("up-state")) $("up-state").textContent = tips[phase] || st.detail || "";
    if ($("btn-up-start")) {
      $("btn-up-start").classList.toggle("hidden", !(phase === "found" || phase === "error"));
      $("btn-up-start").textContent = phase === "found" ? "立即升级到 " + (st.latest.version || "") : "重新升级";
    }
    if ($("up-notes") && st.latest) {
      $("up-notes").textContent = (st.latest.notes || "") + (st.latest.published ? "（" + st.latest.published + "）" : "");
    }
  }

  async function refreshUpdate() {
    try {
      const st = await api("update.state");
      renderUpdate(st);
      if (["downloading", "installing"].includes(st.phase)) {
        clearTimeout(upTimer);
        upTimer = setTimeout(refreshUpdate, 1200);
      }
    } catch (e) { /* 忽略 */ }
  }

  function bindUpdate() {
    if (!$("btn-up-check")) return;
    refreshUpdate();
    $("btn-up-check").addEventListener("click", async () => {
      renderUpdate({ phase: "checking" });
      try {
        const st = await api("update.check");
        renderUpdate(st);
        if (st.phase === "found") toast("发现新版本 " + st.latest.version);
        else toast(st.detail || "已经是最新版本");
      } catch (e) { toast(e.message); }
    });
    $("btn-up-start").addEventListener("click", async () => {
      try {
        const st = await api("update.start");
        renderUpdate(st);
        clearTimeout(upTimer);
        upTimer = setTimeout(refreshUpdate, 800);
      } catch (e) { toast(e.message); }
    });
    $("up-channel").addEventListener("change", async () => {
      try {
        await api("update.channel", { channel: $("up-channel").value });
        toast("已切换到 " + $("up-channel").value + " 通道");
        refreshUpdate();
      } catch (e) { toast(e.message); }
    });
    $("btn-up-rollback").addEventListener("click", async () => {
      if (!confirm("回滚到上一次升级前的版本？软件会重启。")) return;
      try {
        await api("update.rollback");
        toast("已回滚，正在重启…");
        setTimeout(() => location.reload(), 4000);
      } catch (e) { toast(e.message); }
    });
  }

  registerPage("settings", {
  async init() {
    bind();
    // 远端静态站靠 URL 决定显示哪一栏（本机是服务端渲染好的；页面切换按钮已按要求去掉）
    const raw = (location.pathname.replace(/\/$/, "").split("/").pop() || "personal");
    const key = ["personal", "network", "control", "update"].includes(raw) ? raw : "personal";
    ["personal", "network", "control", "update"].forEach((k) => {
      const sec = $("tab-" + k);
      if (sec) sec.classList.toggle("hidden", k !== key);
    });
    try {
      const s = await CC.session();
      local = !!s.local;
      const d = await api("settings.get");
      cfg = d.config || {};
      if ($("set-tts-voice")) {
        const sel = $("set-tts-voice");
        sel.innerHTML = "";
        (d.voices || []).forEach((v) => {
          const o = document.createElement("option");
          o.value = v.id;
          o.textContent = v.name;
          sel.appendChild(o);
        });
      }
      fill();
      if ($("tab-network")) await loadNetwork();
    } catch (e) { toast(e.message); }
    CC.fillDrawer();
  },
});
})();