/* 设备管理（独立站点 device.xhzx.qzz.io）
 * 纯前端 + Cloudflare REST 直连：不经过教室电脑、不需要先连 P2P。
 * 管理密码与令牌校验全部在 Worker 侧完成。
 */
const CLOUD = "https://signal.xhzx.qzz.io";
const LS_TOK = "cc_dev_token";
const LS_EXP = "cc_dev_exp";

const $ = (id) => document.getElementById(id);

function token() {
  const t = localStorage.getItem(LS_TOK) || "";
  const exp = parseInt(localStorage.getItem(LS_EXP) || "0", 10);
  if (!t) return "";
  if (exp && Date.now() > exp) {
    localStorage.removeItem(LS_TOK);
    localStorage.removeItem(LS_EXP);
    return "";
  }
  return t;
}

function setToken(t, exp) {
  localStorage.setItem(LS_TOK, t);
  if (exp) localStorage.setItem(LS_EXP, String(exp));
}

function dropToken() {
  localStorage.removeItem(LS_TOK);
  localStorage.removeItem(LS_EXP);
}

const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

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

function showLoggedIn(on) {
  $("lock-card").hidden = on;
  $("new-card").hidden = !on;
  $("list-card").hidden = !on;
  $("btn-lock").hidden = !on;
}

async function loadList() {
  const d = await cloud("/api/device/devices", { token: token() });
  const rows = d.devices || [];
  $("count").textContent = rows.length;
  $("empty").hidden = rows.length > 0;
  const tb = $("tbody");
  tb.innerHTML = "";
  rows.forEach((dev) => {
    const tr = document.createElement("tr");
    tr.innerHTML =
      "<td>" + esc(dev.name) + "</td>" +
      '<td class="mono">' + esc(dev.hostname) + "</td>" +
      '<td class="mono">' + esc(dev.code) + "</td>";
    const td = document.createElement("td");
    const ren = document.createElement("button");
    ren.className = "btn mini";
    ren.textContent = "改名";
    ren.onclick = () => renameDev(dev);
    td.appendChild(ren);
    const del = document.createElement("button");
    del.className = "btn mini danger";
    del.textContent = "删除";
    del.style.marginLeft = "6px";
    del.onclick = () => deleteDev(dev);
    td.appendChild(del);
    tr.appendChild(td);
    tb.appendChild(tr);
  });
}

async function renameDev(dev) {
  const name = prompt("新的设备名", dev.name || "");
  if (!name || name === dev.name) return;
  try {
    await cloud("/api/device/devices/rename", { token: token(), body: { code: dev.code, name } });
    await loadList();
  } catch (e) { alert(e.message); }
}

async function deleteDev(dev) {
  if (!confirm("删除「" + (dev.name || dev.hostname) + "」？主机名会一起释放。")) return;
  try {
    await cloud("/api/device/devices/delete", { token: token(), body: { code: dev.code } });
    await loadList();
  } catch (e) { alert(e.message); }
}

async function login() {
  const pw = $("pw").value.trim();
  if (!pw) return;
  $("lock-msg").textContent = "验证中…";
  $("lock-msg").className = "msg";
  try {
    const d = await cloud("/api/admin/login", { body: { password: pw } });
    setToken(d.token, d.exp);
    $("pw").value = "";
    $("lock-msg").textContent = "";
    showLoggedIn(true);
    await loadList();
  } catch (e) {
    $("lock-msg").textContent = e.message || "密码不对";
    $("lock-msg").className = "msg err";
  }
}

async function addDev() {
  const code = $("new-code").value.trim().toUpperCase();
  const hostname = $("new-host").value.trim().toLowerCase();
  const name = $("new-name").value.trim();
  if (!code || !hostname || !name) {
    $("add-msg").textContent = "三项都要填";
    $("add-msg").className = "msg err";
    return;
  }
  $("add-msg").textContent = "正在向云端申领主机名…";
  $("add-msg").className = "msg";
  try {
    await cloud("/api/device/devices/add", { token: token(), body: { code, hostname, name } });
    $("add-msg").textContent = "已新建：" + name;
    $("new-host").value = "";
    $("new-name").value = "";
    await loadList();
  } catch (e) {
    $("add-msg").textContent = e.message;
    $("add-msg").className = "msg err";
  }
}

function init() {
  $("btn-login").onclick = login;
  $("pw").onkeydown = (e) => { if (e.key === "Enter") login(); };
  $("btn-add").onclick = addDev;
  $("btn-lock").onclick = () => { dropToken(); showLoggedIn(false); };
  if (token()) {
    showLoggedIn(true);
    loadList().catch((e) => {
      if (e.code === "need_admin") { dropToken(); showLoggedIn(false); }
    });
  } else {
    showLoggedIn(false);
  }
}

document.addEventListener("DOMContentLoaded", init);
