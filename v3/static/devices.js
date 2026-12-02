/* 设备管理（只在本机可用）：新建 / 重命名 / 删除 / 重新申领 */
(() => {
  const { $, api, toast, esc } = CC;
  let list = [];

  async function load() {
    const d = await api("device.list");
    list = d.devices || [];
    $("self-code").textContent = d.self_code || "—";
    $("self-host").textContent = d.hostname || "—";
    $("self-name").textContent = d.device_name || "—";
    const code = $("new-code");
    if (!code.value) code.value = d.self_code || "";
    const host = $("new-host");
    if (!host.value) host.value = "";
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
        '<td>' + esc(d.name || "") + (d.is_self ? ' <span class="dev-tag">本机</span>' : "") + "</td>" +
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
      await api("device.add", { code, hostname, name });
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
      await api("device.rename", { code: d.code, name });
      toast("已重命名");
      await load();
    } catch (e) { toast(e.message); }
  }

  async function remove(d) {
    if (!confirm("删除设备「" + (d.name || d.hostname) + "」？主机名会一并释放。")) return;
    try {
      await api("device.delete", { code: d.code });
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

  document.addEventListener("DOMContentLoaded", async () => {
    await CC.session();
    try {
      await load();
    } catch (e) { toast(e.message); }
    $("btn-add").addEventListener("click", add);
    $("btn-reclaim").addEventListener("click", reclaim);
    CC.fillDrawer();
  });
})();
