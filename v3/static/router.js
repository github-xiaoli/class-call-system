/* 单页外壳路由：切页只替换 #cc-view 的内容，P2P 连接与音频轨始终不断。
 *
 * 关键点：所有页面脚本只加载一次，各自通过 registerPage(name, {init, destroy}) 注册；
 * 路由负责 拉取 partial → 注入 → 调 init；离开时调 destroy（停定时器/播放器）。
 */
const CC_PAGE_TITLES = {
  index: "班级叫号器",
  roster: "名条管理",
  files: "文件传输",
  monitor: "班级监控",
  remote: "远程控制",
  logs: "运行日志",
  devices: "设备管理",
  settings: "设置",
};
const CC_PAGE_PATHS = {
  index: "/",
  roster: "/roster",
  files: "/files",
  monitor: "/monitor",
  remote: "/remote",
  logs: "/logs",
  devices: "/devices",
  settings: "/settings/personal",
};
const CC_PAGEDEFS = {};
let ccCurrent = null;
let ccBusy = false;

function registerPage(name, def) {
  CC_PAGEDEFS[name] = def || {};
}

function pageFromPath(path) {
  const p = (path || "/").replace(/\/+$/, "") || "/";
  if (p === "/" || p === "") return "index";
  if (p.startsWith("/settings")) return "settings";
  const key = p.slice(1).split("/")[0];
  return CC_PAGEDEFS[key] ? key : "index";
}

function markActiveNav(name) {
  const cur = (location.pathname || "/").replace(/\/+$/, "") || "/";
  document.querySelectorAll(".app-item").forEach((a) => {
    const href = (a.getAttribute("href") || "/").replace(/\/+$/, "") || "/";
    const target = a.dataset.page || pageFromPath(href);
    let on = target === name;
    // 设置类有四个子页：只点亮当前路径对应的那一个，
    // 否则四个会一起变蓝（底色看起来就是错的）
    if (target === "settings") {
      // Cloudflare Pages 会把 /settings/network 规范成 /settings，这时按 ?tab= 或默认「个性化」处理
      const tab = new URLSearchParams(location.search).get("tab") || "";
      const curHref = cur === "/settings" ? "/settings/" + (tab || "personal") : cur;
      on = on && href === curHref;
    }
    a.classList.toggle("active", on);
  });
}

async function navigate(name, push, href) {
  if (ccBusy) return;
  const target = CC_PAGEDEFS[name] ? name : "index";
  ccBusy = true;
  const view = document.getElementById("cc-view");
  try {
    if (ccCurrent && CC_PAGEDEFS[ccCurrent] && CC_PAGEDEFS[ccCurrent].destroy) {
      try { CC_PAGEDEFS[ccCurrent].destroy(); } catch (e) { /* 页面清理失败不影响切页 */ }
    }
    const html = await fetch("/partials/" + target + ".html", { cache: "no-store" }).then((r) => {
      if (!r.ok) throw new Error("页面片段加载失败：" + r.status);
      return r.text();
    });
    const cls = (html.match(/<!--\s*cc-main-class:\s*([^\s]+)\s*-->/) || [])[1] || "page-wrap";
    view.className = cls;
    view.innerHTML = html.replace(/<!--\s*cc-main-class:[^>]*-->\s*/, "");
    document.title = (CC_PAGE_TITLES[target] || "班级叫号器") + " · 班级叫号器";
    const title = document.getElementById("cc-title");
    if (title) title.textContent = CC_PAGE_TITLES[target] || "班级叫号器";
    // 监控要摄像头模式、其余要屏幕模式（只在真正需要时切，避免多余重连）
    window.__CC_MODE = target === "monitor" ? "camera" : "screen";
    ccCurrent = target;
    if (push !== false) {
      const url = href || CC_PAGE_PATHS[target] || "/";
      if (url.startsWith("/") && location.pathname + location.search !== url) {
        try { history.pushState({ page: target }, "", url); } catch (err) { /* 非法地址就别改 URL */ }
      }
    }
    markActiveNav(target);
    const def = CC_PAGEDEFS[target];
    if (def && def.init) {
      // 页面初始化最多等 10 秒：比如校外未连接时 init 会去等「连接对话框」，
      // 用户不理会就会把 ccBusy 一直挂住，表现就是「切页没反应、很卡」。
      await Promise.race([
        Promise.resolve(def.init()),
        new Promise((r) => setTimeout(() => r("timeout"), 10000)),
      ]);
    }
    window.scrollTo(0, 0);
  } catch (e) {
    view.className = "page-wrap";
    view.innerHTML = '<div class="panel"><p class="hint">页面加载失败：' + (e.message || e) + "</p></div>";
  } finally {
    ccBusy = false;
  }
}

function ccGo(name, href) {
  navigate(name, true, href);
}

document.addEventListener("click", (e) => {
  const a = e.target.closest("a[href], button[data-page]");
  if (!a) return;
  if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return;
  // 下载链接（blob:/data:）、外站链接、新窗口链接都不要当成站内路由，
  // 否则会把 blob URL 塞进 history.pushState 直接报错（文件下载页就是这么崩的）。
  if (a.hasAttribute("download") || a.target === "_blank") return;
  const raw = a.getAttribute("href") || "";
  if (raw && !raw.startsWith("/")) return;          // blob: / https: / mailto: / #
  const name = a.dataset.page || pageFromPath(raw);
  if (!CC_PAGEDEFS[name]) return;
  e.preventDefault();
  document.body.classList.remove("drawer-open", "edge-open");
  ccGo(name, raw || undefined);
});

window.addEventListener("popstate", () => navigate(pageFromPath(location.pathname), false));

document.addEventListener("DOMContentLoaded", async () => {
  const start = window.__CC_INITIAL_PAGE
    || (new URLSearchParams(location.search).get("p"))
    || pageFromPath(location.pathname);

  // 校外模式：先把连接框要出来，再渲染页面。
  // 以前是先渲染整页、弹出连接框，用户会觉得「页面刷了两次」。
  const remote = window.CC && CC.state && CC.state.remote;
  if (remote && window.P2P && !P2P.isReady()) {
    const view = document.getElementById("cc-view");
    if (view) {
      view.className = "page-wrap";
      view.innerHTML = '<div class="panel" style="max-width:420px;margin:36px auto;text-align:center">'
        + '<p class="hint">正在准备连接教室电脑…</p></div>';
    }
    try {
      await CC.connectDialog();
    } catch (e) { /* 用户取消就正常渲染页面 */ }
  }
  navigate(CC_PAGEDEFS[start] ? start : "index", false);
});
