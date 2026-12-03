/* 子页面左侧边缘应用列表：滑出 / 高亮当前 / 移到中间自动收起
 *
 * 这个脚本是同步加载的，被 include 在 #btn-apps（顶栏）之前，
 * 直接绑定会拿到 null 并静默跳过 → 左上角按钮永远没事件。
 * 所以所有绑定都放到 DOMContentLoaded 之后。
 */
(function () {
  const $ = (id) => document.getElementById(id);
  const open = () => document.body.classList.add("edge-open");
  const close = () => document.body.classList.remove("edge-open", "drawer-open");

  function markActive() {
    const here = location.pathname.replace(/\/$/, "") || "/";
    document.querySelectorAll(".app-item").forEach((a) => {
      const href = (a.getAttribute("href") || "").replace(/\/$/, "") || "/";
      if (href === here) a.classList.add("active");
      if (a.classList.contains("home")) a.classList.toggle("active", here === "/");
    });
  }

  function bind() {
    const tab = $("edge-tab");
    if (tab) tab.addEventListener("click", () => document.body.classList.add("drawer-open"));
    const apps = $("btn-apps");
    if (apps) apps.addEventListener("click", () => document.body.classList.add("drawer-open"));
    const closeBtn = $("drawer-close");
    if (closeBtn) closeBtn.addEventListener("click", close);
    const mask = $("drawer-mask");
    if (mask) mask.addEventListener("click", close);
    markActive();
  }

  document.addEventListener("mousemove", (e) => {
    const opened = document.body.classList.contains("edge-open") ||
                   document.body.classList.contains("drawer-open");
    if (!opened && e.clientX <= 16) open();
    else if (opened && e.clientX > 300 && !document.body.classList.contains("drawer-open")) close();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }
})();
