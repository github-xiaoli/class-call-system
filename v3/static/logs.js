/* 运行日志 */
(() => {
  const { $, api, toast } = CC;
  const esc = CC.esc || function (v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  };

  async function load() {
    try {
      const d = await api("logs.list", { limit: 300 });
      const ul = $("log-list");
      ul.innerHTML = "";
      const logs = d.logs || [];
      $("log-empty").classList.toggle("hidden", logs.length > 0);
      const frag = document.createDocumentFragment();
      logs.forEach((l) => {
        const li = document.createElement("li");
        li.innerHTML = '<span class="t">' + esc(l.ts) + '</span><span class="k">' + esc(l.kind)
          + '</span><span class="d">' + esc(l.detail || "") + "</span>";
        frag.appendChild(li);
      });
      ul.appendChild(frag);
    } catch (e) { toast(e.message); }
  }

  registerPage("logs", {
  async init() {
    const refresh = $("btn-refresh");
    if (refresh) refresh.addEventListener("click", load);
    const clear = $("btn-clear");
    if (clear) clear.addEventListener("click", async () => {
      if (!confirm("确定清空日志吗？")) return;
      try { await api("logs.clear"); load(); } catch (e) { toast(e.message); }
    });
    load();
    CC.fillDrawer();
  },
});
})();