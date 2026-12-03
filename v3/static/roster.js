/* 名条管理 */
(() => {
  const { $, api, toast, esc } = CC;
  let roster = [];
  let csvText = "";

  async function load() {
    const d = await api("roster.list");
    roster = d.roster || [];
    render();
  }

  function render() {
    const ol = $("list");
    ol.innerHTML = "";
    const frag = document.createDocumentFragment();
    roster.forEach((s) => {
      const li = document.createElement("li");
      li.innerHTML = '<span class="num">' + esc(s.number) + '</span><span class="nm">' + esc(s.name) + "</span>";
      const del = document.createElement("button");
      del.className = "mini danger";
      del.textContent = "删除";
      del.addEventListener("click", () => remove(s.number));
      li.appendChild(del);
      frag.appendChild(li);
    });
    ol.appendChild(frag);
    $("summary").textContent = "共 " + roster.length + " 条名条";
  }

  async function add() {
    const number = $("add-number").value.trim();
    const name = $("add-name").value.trim();
    if (!number || !name) { toast("学号和姓名都不能为空"); return; }
    try {
      await api("roster.add", { number, name });
      $("add-number").value = "";
      $("add-name").value = "";
      $("add-number").focus();
      toast("已添加 " + name);
      await load();
    } catch (e) { toast("添加失败：" + e.message); }
  }

  async function remove(number) {
    try {
      await api("roster.delete", { number });
      toast("已删除 " + number);
      await load();
    } catch (e) { toast("删除失败：" + e.message); }
  }

  async function clearAll() {
    if (!confirm("确定清空全部名条吗？此操作不可撤销。")) return;
    try {
      await api("roster.clear");
      toast("已清空");
      await load();
    } catch (e) { toast("清空失败：" + e.message); }
  }

  /* ------------------------------------------------------------------ CSV */
  /** 读 CSV 文本：中文 Windows 上 Excel 导出的是 GBK/GB18030，
   *  直接用 file.text()（按 UTF-8 解）就会变乱码。这里自动识别编码。 */
  async function readCsvText(file) {
    const buf = new Uint8Array(await file.arrayBuffer());
    if (buf.length >= 3 && buf[0] === 0xEF && buf[1] === 0xBB && buf[2] === 0xBF) {
      return new TextDecoder("utf-8").decode(buf);
    }
    if (buf.length >= 2 && buf[0] === 0xFF && buf[1] === 0xFE) {
      return new TextDecoder("utf-16le").decode(buf);
    }
    if (buf.length >= 2 && buf[0] === 0xFE && buf[1] === 0xFF) {
      return new TextDecoder("utf-16be").decode(buf);
    }
    try {
      return new TextDecoder("utf-8", { fatal: true }).decode(buf);
    } catch (e) {
      try { return new TextDecoder("gb18030").decode(buf); } catch (e2) { /* 忽略 */ }
      return new TextDecoder("utf-8").decode(buf);
    }
  }

  /** 清掉待导入的 CSV（文本 + 预览面板 + 文件框） */
  function resetCsvDraft() {
    csvText = "";
    const panel = $("csv-panel");
    if (panel) panel.classList.add("hidden");
    const file = $("csv-file");
    if (file) file.value = "";
    const sum = $("csv-summary");
    if (sum) sum.textContent = "";
  }

  /** 猜首行是不是表头：出现「学号/姓名/序号」之类字样才算，否则默认不跳过，
   *  免得像「1,陈瑾萱」这种第一行就是学生数据的文件把第一个学生吃掉。 */
  function guessHasHeader(text) {
    const first = String(text || "").split(/\r?\n/)[0] || "";
    return /学号|姓名|名字|序号|编号|班级|座号|name|number|id/i.test(first);
  }

  async function pickFile(file) {
    if (!file) return;
    csvText = await readCsvText(file);
    const cb = $("csv-has-header");
    if (cb) cb.checked = guessHasHeader(csvText);   // 自动判断，用户仍可手动改
    await refreshPreview();
  }

  function fillColumns(cols) {
    ["csv-number-col", "csv-name-col"].forEach((id, idx) => {
      const sel = $(id);
      sel.innerHTML = "";
      cols.forEach((c, i) => {
        const o = document.createElement("option");
        o.value = String(i);
        o.textContent = (i + 1) + " · " + (c || "（空）");
        sel.appendChild(o);
      });
      if (cols.length > idx) sel.value = String(idx);
    });
  }

  /** 用当前文件重新算一次预览（勾选表头时也走这里） */
  async function refreshPreview() {
    if (!csvText) return;
    try {
      const p = await api("roster.preview", {
        text: csvText,
        has_header: $("csv-has-header").checked,
      });
      fillColumns(p.columns || []);
      renderPreview(p);
      $("csv-summary").textContent = "读取到 " + p.total_rows + " 行"
        + ($("csv-has-header").checked ? "（已跳过表头）" : "（首行按数据导入）");
      $("csv-panel").classList.remove("hidden");
    } catch (e) { toast(e.message); }
  }

  function renderPreview(p) {
    const t = $("csv-preview");
    t.innerHTML = "";
    const thead = document.createElement("thead");
    const hr = document.createElement("tr");
    (p.columns || []).forEach((c) => {
      const th = document.createElement("th");
      th.textContent = c || "（空）";
      hr.appendChild(th);
    });
    thead.appendChild(hr);
    t.appendChild(thead);
    const tb = document.createElement("tbody");
    (p.rows || []).slice(0, 12).forEach((row) => {
      const tr = document.createElement("tr");
      row.forEach((cell) => {
        const td = document.createElement("td");
        td.textContent = cell;
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    t.appendChild(tb);
  }

  async function doImport() {
    try {
      const d = await api("roster.import", {
        text: csvText,
        number_col: parseInt($("csv-number-col").value, 10) || 0,
        name_col: parseInt($("csv-name-col").value, 10) || 1,
        has_header: $("csv-has-header").checked,
        mode: $("csv-mode").value,
      });
      toast("导入成功：" + d.imported + " 条");
      $("csv-panel").classList.add("hidden");
      $("csv-file").value = "";
      csvText = "";
      await load();
    } catch (e) { toast("导入失败：" + e.message); }
  }

  function bind() {
    $("btn-add").addEventListener("click", add);
    $("add-name").addEventListener("keydown", (e) => { if (e.key === "Enter") add(); });
    $("btn-import").addEventListener("click", () => $("csv-file").click());
    $("csv-has-header").addEventListener("change", refreshPreview);
    $("csv-file").addEventListener("change", (e) => pickFile(e.target.files[0]));
    $("btn-csv-import").addEventListener("click", doImport);
    $("btn-csv-cancel").addEventListener("click", () => {
      $("csv-panel").classList.add("hidden");
      csvText = "";
    });
    $("btn-clear-all").addEventListener("click", clearAll);
  }

  registerPage("roster", {
  async init() {
    resetCsvDraft();       // 每次进来都从「没有待导入文件」开始
    bind();
    try { await load(); } catch (e) { toast(e.message); }
    CC.fillDrawer();
  },
  destroy() {
    resetCsvDraft();
  },
});
})();