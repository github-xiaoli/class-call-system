/* 远程控制：画面 + 指针输入（常用按键已按要求删除） */
(() => {
  const { $, api, toast } = CC;
  let view = null;
  let canvas = null;
  let lastMove = 0;
  let active = false;

  function point(ev) {
    const r = canvas.getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)),
      y: Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height)),
    };
  }

  function send(event) {
    if (!active) return;
    api("input", { event }).catch((e) => {
      if (!/注入失败/.test(e.message)) toast(e.message);
    });
  }

  /** 有些元素在新版界面里去掉了（比如旧的「已连接/未连接」小字），取不到就跳过 */
  function setText(id, text) {
    const el = $(id);
    if (el) el.textContent = text;
  }

  async function start() {
    active = true;
    canvas = $("screen");
    if (CC.state.remote && (!P2P.isReady() || P2P.status().mode !== "screen")) {
      await P2P.connect(P2P.savedRoom(), P2P.savedPin(), "screen");
    }
    try {
      const s = await api("screen.size");
      $("screen-status").textContent = "被控屏幕 " + s.width + " × " + s.height;
    } catch (e) { toast(e.message); }
    view = CC.viewer(canvas);
    view.start();
    $("btn-start").classList.add("hidden");
    $("btn-stop").classList.remove("hidden");
    setText("remote-state", "已连接");
  }

  function stop() {
    active = false;
    if (view) view.stop();
    canvas.classList.add("hidden");
    $("screen-hint").classList.remove("hidden");
    $("screen-hint").textContent = "已停止";
    $("btn-start").classList.remove("hidden");
    $("btn-stop").classList.add("hidden");
    setText("remote-state", "未连接");
  }

  function bindCanvas() {
    const c = $("screen");
    c.addEventListener("pointerdown", (e) => {
      c.setPointerCapture(e.pointerId);
      const p = point(e);
      send({ type: "down", button: e.button === 2 ? "right" : "left", x: p.x, y: p.y });
    });
    c.addEventListener("pointermove", (e) => {
      if (!active) return;
      const now = performance.now();
      if (e.buttons === 0 && now - lastMove < 60) return;
      lastMove = now;
      const p = point(e);
      send({ type: "move", x: p.x, y: p.y });
    });
    c.addEventListener("pointerup", (e) => {
      const p = point(e);
      send({ type: "up", button: e.button === 2 ? "right" : "left", x: p.x, y: p.y });
    });
    c.addEventListener("dblclick", (e) => {
      const p = point(e);
      send({ type: "click", x: p.x, y: p.y, button: "left" });
    });
    c.addEventListener("contextmenu", (e) => e.preventDefault());
    c.addEventListener("wheel", (e) => {
      e.preventDefault();
      send({ type: "scroll", dx: Math.sign(e.deltaX), dy: Math.sign(e.deltaY) });
    }, { passive: false });
    let lastY = null;
    c.addEventListener("touchmove", (e) => {
      if (e.touches.length !== 2) { lastY = null; return; }
      const y = (e.touches[0].clientY + e.touches[1].clientY) / 2;
      if (lastY !== null) send({ type: "scroll", dx: 0, dy: y > lastY ? 3 : -3 });
      lastY = y;
      e.preventDefault();
    }, { passive: false });
  }

  registerPage("remote", {
  async init() {
    window.__CC_MODE = "screen";   // 远程控制要的是屏幕
    await CC.session();
    CC.mountSwitchButton();
    bindCanvas();
    $("btn-start").addEventListener("click", start);
    $("btn-stop").addEventListener("click", stop);
    $("btn-fullscreen").addEventListener("click", () => {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      else document.documentElement.requestFullscreen().catch(() => {});
    });
    window.addEventListener("beforeunload", () => { if (view) view.stop(); });
    CC.fillDrawer();
  },
  destroy() {
    active = false;
    if (view) { try { view.stop(); } catch (e) { /* ignore */ } }
    view = null;
  },
});
})();