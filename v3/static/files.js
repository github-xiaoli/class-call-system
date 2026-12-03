/* 文件传输：浏览 / 下载 / 上传 / 新建 / 重命名 / 删除 */
(() => {
  const { $, api, toast, esc } = CC;
  let cwd = "";
  let parent = "";

  async function loadDrives() {
    const d = await api("fs.drives");
    const sel = $("drive-select");
    sel.innerHTML = "";
    (d.drives || []).forEach((dr) => {
      const o = document.createElement("option");
      o.value = dr.path;
      // 只显示盘符和卷名，不要再拼 "C:\"：这个下拉选的是「盘」，
      // 拼上路径会让人误以为它就是当前目录（真正的目录看下面「当前路径」）。
      o.textContent = dr.name || dr.path;
      sel.appendChild(o);
    });
    if (d.drives && d.drives.length) {
      const saved = localStorage.getItem("cc_last_dir");
      const pick = (saved && saved.slice(0, 2) === d.drives[0].path.slice(0, 2)) ? saved : d.drives[0].path;
      await open(pick);
    }
  }

  /** 盘符下拉跟着当前路径走。
   *  下拉里除了盘符还有「桌面 / 文档 / 下载 / 用户目录」这些快捷入口，
   *  所以先按完整路径精确匹配，匹配不到再退回同一个盘。 */
  function syncDriveSelect() {
    const sel = $("drive-select");
    if (!sel || !cwd) return;
    const norm = (v) => String(v || "").replace(/[\\/]+$/, "").toLowerCase();
    const cur = norm(cwd);
    const opts = [...sel.options];
    const hit = opts.find((o) => norm(o.value) === cur)
      || opts.find((o) => norm(o.value).slice(0, 2) === cur.slice(0, 2));
    if (hit && sel.value !== hit.value) sel.value = hit.value;
  }

  async function open(path) {
    try {
      const d = await api("fs.list", { path });
      cwd = d.path;
      parent = d.parent;
      localStorage.setItem("cc_last_dir", cwd);
      $("cur-path").textContent = cwd;
      syncDriveSelect();
      render(d.entries || []);
    } catch (e) {
      toast(e.message);
      // 路径失效就退回第一个盘
      try {
        const dr = await api("fs.drives");
        if (dr.drives && dr.drives.length && dr.drives[0].path !== path) await open(dr.drives[0].path);
      } catch (e2) { /* ignore */ }
    }
  }

  function render(entries) {
    const tb = $("fs-tbody");
    tb.innerHTML = "";
    $("fs-empty").classList.toggle("hidden", entries.length > 0);
    $("fs-empty").textContent = "这个文件夹是空的";
    const frag = document.createDocumentFragment();
    entries.forEach((f) => {
      const tr = document.createElement("tr");
      const nameTd = document.createElement("td");
      nameTd.className = "fs-name";
      nameTd.innerHTML = (f.is_dir ? "📁 " : "📄 ") + esc(f.name);
      if (f.is_dir) {
        nameTd.style.cursor = "pointer";
        nameTd.addEventListener("click", () => open(join(cwd, f.name)));
      }
      const sizeTd = document.createElement("td");
      sizeTd.textContent = f.size_text;
      const mtimeTd = document.createElement("td");
      mtimeTd.className = "fs-mtime";
      mtimeTd.textContent = f.mtime;
      const opTd = document.createElement("td");

      const dl = document.createElement("button");
      dl.className = "mini";
      dl.textContent = f.is_dir ? "打包下载" : "下载";
      dl.addEventListener("click", () => {
        if (f.is_dir) {
          zipPath(join(cwd, f.name));
        } else {
          CC.downloadFile(join(cwd, f.name), f.name).catch((e) => toast("下载失败：" + e.message));
        }
      });
      opTd.appendChild(dl);
      const ren = document.createElement("button");
      ren.className = "mini";
      ren.textContent = "重命名";
      ren.addEventListener("click", () => rename(join(cwd, f.name), f.name));
      opTd.appendChild(ren);

      const del = document.createElement("button");
      del.className = "mini danger";
      del.textContent = "删除";
      del.addEventListener("click", () => remove(join(cwd, f.name), f.name, f.is_dir));
      opTd.appendChild(del);

      tr.append(nameTd, sizeTd, mtimeTd, opTd);
      frag.appendChild(tr);
    });
    tb.appendChild(frag);
  }

  function join(dir, name) {
    return dir.endsWith("\\") ? dir + name : dir + "\\" + name;
  }

  async function mkdir() {
    const name = prompt("新建文件夹名称");
    if (!name) return;
    try {
      await api("fs.mkdir", { path: cwd, name });
      toast("已创建：" + name);
      open(cwd);
    } catch (e) { toast("创建失败：" + e.message); }
  }

  async function rename(path, old) {
    const name = prompt("新的名称", old);
    if (!name || name === old) return;
    try {
      await api("fs.rename", { path, new_name: name });
      toast("已重命名");
      open(cwd);
    } catch (e) { toast("重命名失败：" + e.message); }
  }

  async function remove(path, name, isDir) {
    const tip = isDir ? "确定删除文件夹「" + name + "」及其全部内容吗？" : "确定删除「" + name + "」吗？";
    if (!confirm(tip)) return;
    try {
      await api("fs.delete", { path });
      toast("已删除");
      open(cwd);
    } catch (e) { toast("删除失败：" + e.message); }
  }

  /** 打包下载：让主机把目录压成 zip，再按块下载 */
  async function zipPath(path) {
    if (!path) return;
    toast("正在打包…", 1200);
    try {
      const d = await api("fs.zip", { path });
      await CC.downloadFile(d.path, d.name, d.size);
      const sz = d.size < 1024 * 1024
        ? (d.size / 1024).toFixed(1) + " KB"
        : (d.size / 1024 / 1024).toFixed(1) + " MB";
      toast("已打包 " + d.count + " 个文件（" + sz + "）");
    } catch (e) {
      toast("打包失败：" + e.message);
    }
  }

  function upload(files, input) {
    if (!files || !files.length) return;
    const box = $("upload-progress");
    box.classList.remove("hidden");
    $("up-name").textContent = files.length === 1 ? files[0].name : files.length + " 个文件";
    $("up-pct").textContent = "0%";
    $("up-fill").style.width = "0%";

    CC.uploadFiles(cwd, Array.from(files), (ratio) => {
      const pct = Math.round(ratio * 100);
      $("up-pct").textContent = pct + "%";
      $("up-fill").style.width = pct + "%";
    })
      .then(() => {
        box.classList.add("hidden");
        toast("上传完成");
        open(cwd);
      })
      .catch((e) => {
        box.classList.add("hidden");
        toast("上传失败：" + e.message);
      });
  }

  function bind() {
    $("drive-select").addEventListener("change", (e) => open(e.target.value));
    $("btn-up").addEventListener("click", () => { if (parent) open(parent); });
    $("btn-refresh").addEventListener("click", () => open(cwd));
    $("btn-mkdir").addEventListener("click", mkdir);
    $("file-upload").addEventListener("change", (e) => upload(e.target.files));
    const dirInput = $("dir-upload");
    if (dirInput) {
      dirInput.addEventListener("change", (e) => upload(e.target.files, e.target));
    }
    const zipBtn = $("btn-zip");
    if (zipBtn) zipBtn.addEventListener("click", () => zipPath(cwd));
    const zone = $("drop-zone");
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drag"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("drag"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("drag");
      upload(e.dataTransfer.files);
    });
  }

  registerPage("files", {
  async init() {
    bind();
    try { await loadDrives(); } catch (e) { toast(e.message); }
    CC.fillDrawer();
  },
});
})();