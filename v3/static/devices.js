/* 设备管理（需要「管理密码」，服务端校验）：新建 / 重命名 / 删除 / 重新申领
 *
 * 密码不靠前端藏：所有 device.* 命令都要带服务端签发的管理令牌，
 * 没令牌一律 403（HTTP 和 P2P 走同一套）。
 */
(() => {
  const { $, api, toast } = CC;
  // CC 在不同版本里导出过不同的字段，esc 有可能没暴露出来，这里自带一份
  const esc = CC.esc || function (v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  };
  const LS_TOK = "cc_admin_token";     // 存在 localStorage：2 小时内再进页面不用重输
  const LS_EXP = "cc_admin_exp";
  let list = [];

  function token() {
    const t = localStorage.getItem(LS_TOK) || "";
    const exp = parseInt(localStorage.getItem(LS_EXP) || "0", 10);
    if (!t) return "";
    if (exp && Date.now() > exp) {          // 过期就清掉，别拿旧令牌硬试
      localStorage.removeItem(LS_TOK);
      localStorage.removeItem(LS_EXP);
      return "";
    }
    return t;
  }

  function saveToken(tok, exp) {
    localStorage.setItem(LS_TOK, tok);
    if (exp) localStorage.setItem(LS_EXP, String(exp));
  }

  function dropToken() {
    localStorage.removeItem(LS_TOK);
    localStorage.removeItem(LS_EXP);
  }

  /* 设备表和管理密码都在 Cloudflare 上：这里直接连云端 REST，
     不需要先跟教室电脑建立 P2P 连接。 */
  function cloudBase() {
    // config.js 里的 CC_SIGNAL 是 wss:// 的信令地址，取 HTTPS 的 REST 要换协议
    let u = window.CC_SIGNAL || "https://signal.xhzx.qzz.io";
    u = String(u).replace(/^wss:\/\//i, "https://").replace(/^ws:\/\//i, "http://");
    if (!/^https?:\/\//i.test(u)) u = "https://" + u;
    return u.replace(/\/+$/, "");
  }
  const CLOUD = cloudBase();

  async function cloud(path, opts) {
    const o = opts || {};
    const headers = { "Content-Type": "application/json" };
    if (o.token) headers["X-CC-Admin"] = o.token;
    const resp = await fetch(CLOUD + path, {
      method: o.method || (o.body ? "POST" : "GET"),
      headers,
      body: o.body ? JSON.stringify(o.body) : undefined,
    });
    let data = {};
    try { data = await resp.json(); } catch (e) { /* 非 JSON */ }
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.error || ("云端返回 " + resp.status));
      err.code = data.code || (resp.status === 403 ? "need_admin" : "cloud_error");
      throw err;
    }
    return data;
  }

  async function guarded(cmd, payload) {
    const t = token();
    const body = payload || {};
    switch (cmd) {
      case "device.list":
        return await cloud("/api/device/devices", { token: t });
      case "device.add":
        return await cloud("/api/device/devices/add", { token: t, body });
      case "device.rename":
        return await cloud("/api/device/devices/rename", { token: t, body });
      case "device.delete":
        return await cloud("/api/device/devices/delete", { token: t, body });
      default:
        return await api(cmd, Object.assign({}, body, { _admin: t }));
    }
  }

  async function unlock(pw) {
    const d = await cloud("/api/admin/login", { body: { password: pw } });
    saveToken(d.token, d.exp);
    return d.token;
  }

  /* --------------------------------------------------------------- 锁屏 */
  function renderLock(msg) {
    const main = document.getElementById("cc-view");
    main.className = "page-wrap";
    main.innerHTML =
      '<section class="panel" style="max-width:420px;margin:40px auto">' +
      "<h2>设备管理</h2>" +
      '<p class="hint">这个页面需要管理密码。密码在教室电脑的「设置 → 内网服务」里。</p>' +
      '<div class="cc-row" style="margin-top:12px">' +
      '<span class="cc-row-label">管理密码</span>' +
      '<input id="dev-pw" type="password" maxlength="64" placeholder="请输入管理密码" />' +
      '<button id="dev-go" class="btn primary">进入</button>' +
      "</div>" +
      '<p class="hint" id="dev-msg" style="min-height:20px;margin-top:8px">' + esc(msg || "") + "</p>" +
      "</section>";
    const input = document.getElementById("dev-pw");
    const go = document.getElementById("dev-go");
    const submit = async () => {
      const pw = input.value.trim();
      if (!pw) return;
      go.disabled = true;
      go.textContent = "验证中…";
      try {
        await unlock(pw);
        toast("验证通过");
        // 不刷新整页（刷新会重新建连）：直接让路由把这一页重画一遍
        if (window.navigate) navigate("devices", false);
        else location.reload();
      } catch (e) {
        document.getElementById("dev-msg").textContent = e.message || "密码不对";
        go.disabled = false;
        go.textContent = "进入";
      }
    };
    go.addEventListener("click", submit);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
    setTimeout(() => input.focus(), 80);
  }

  /* --------------------------------------------------------------- 列表 */
  /** 本机身份：本机模式问本地接口；校外模式用「记住的那台设备」匹配 */
  async function identity() {
    let code = "", host = "", name = "";
    if (!CC.state.remote) {
      try {
        const s = await api("status");
        code = s.device_code || "";
        host = s.hostname || "";
        name = s.device_name || "";
      } catch (e) { /* 拿不到就算了 */ }
    }
    if (!host && window.P2P && P2P.savedRoom) host = P2P.savedRoom() || "";
    const hit = (list || []).find((x) => x.hostname && x.hostname === host);
    if (hit) {
      code = code || hit.code || "";
      name = name || hit.name || "";
      host = host || hit.hostname || "";
      hit.is_self = true;
    }
    return { code, host, name };
  }

  async function load() {
    let d;
    try {
      d = await guarded("device.list");
    } catch (e) {
      // 云端对象冷启动偶尔会慢一拍，重试一次再说
      if (e.code === "need_admin") throw e;
      await new Promise((r) => setTimeout(r, 1200));
      d = await guarded("device.list");
    }
    list = d.devices || [];
    const me = await identity();
    $("self-code").textContent = me.code || "—";
    $("self-host").textContent = me.host || "—";
    $("self-name").textContent = me.name || "—";
    const code = $("new-code");
    if (code && !code.value) code.value = me.code || "";
    render();
  }

  function render() {
    const tb = $("dev-body");
    tb.innerHTML = "";
    $("dev-count").textContent = list.length;
    $("dev-empty").classList.toggle("hidden", list.length > 0);
    list.forEach((d) => {
      const tr = document.createElement("tr");
      tr.innerHTML =
        "<td>" + esc(d.name || "") + (d.is_self ? ' <span class="dev-tag">本机</span>' : "") + "</td>" +
        '<td class="mono">' + esc(d.hostname || "") + "</td>" +
        '<td class="mono">' + esc(d.code || "") + "</td>";
      const td = document.createElement("td");
      const ren = document.createElement("button");
      ren.className = "mini";
      ren.textContent = "重命名";
      ren.addEventListener("click", () => rename(d));
      td.appendChild(ren);
      if (!d.is_self) {
        const del = document.createElement("button");
        del.className = "mini danger";
        del.textContent = "删除";
        del.addEventListener("click", () => remove(d));
        td.appendChild(del);
      }
      tr.appendChild(td);
      tb.appendChild(tr);
    });
  }

  async function add() {
    const code = $("new-code").value.trim();
    const hostname = $("new-host").value.trim();
    const name = $("new-name").value.trim();
    if (!code || !hostname || !name) { $("add-msg").textContent = "三项都要填"; return; }
    $("add-msg").textContent = "正在向信令服务器申领…";
    try {
      await guarded("device.add", { code, hostname, name });
      $("add-msg").textContent = "已新建设备：" + name;
      $("new-host").value = "";
      $("new-name").value = "";
      toast("已新建设备");
      await load();
    } catch (e) {
      $("add-msg").textContent = e.message;
    }
  }

  async function rename(d) {
    const name = prompt("新的设备名", d.name || "");
    if (!name || name === d.name) return;
    try {
      await guarded("device.rename", { code: d.code, name });
      toast("已重命名");
      await load();
    } catch (e) { toast(e.message); }
  }

  async function remove(d) {
    if (!confirm("删除设备「" + (d.name || d.hostname) + "」？主机名会一并释放。")) return;
    try {
      await guarded("device.delete", { code: d.code });
      toast("已删除");
      await load();
    } catch (e) { toast(e.message); }
  }

  async function reclaim() {
    try {
      const d = await api("device.reclaim");
      toast("本机主机名：" + d.hostname);
      await load();
    } catch (e) { toast(e.message); }
  }

  registerPage("devices", {
    async init() {
      await CC.session();
      if (!token()) { renderLock(); return; }
      try {
        await load();
      } catch (e) {
        if (e.code === "need_admin") {
          dropToken();
          renderLock("登录已过期，请重新输入管理密码");
          return;
        }
        toast(e.message);
      }
      $("btn-add").addEventListener("click", add);
      $("btn-reclaim").addEventListener("click", reclaim);
      CC.fillDrawer();
    },
  });
})();
