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
  async function pickFile(file) {
    if (!file) return;
    csvText = await file.text();
    try {
      const p = await api("roster.preview", { text: csvText, has_header: $("csv-has-header").checked });
      fillColumns(p.columns || []);
      renderPreview(p);
      $("csv-summary").textContent = "读取到 " + p.total_rows + " 行";
      $("csv-panel").classList.remove("hidden");
      toast("请确认学号列和姓名列");
    } catch (e) { toast("读取失败：" + e.message); }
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
    $("csv-file").addEventListener("change", (e) => pickFile(e.target.files[0]));
    $("btn-csv-import").addEventListener("click", doImport);
    $("btn-csv-cancel").addEventListener("click", () => {
      $("csv-panel").classList.add("hidden");
      csvText = "";
    });
    $("btn-clear-all").addEventListener("click", clearAll);
  }

  document.addEventListener("DOMContentLoaded", async () => {
    bind();
    try { await load(); } catch (e) { toast(e.message); }
    CC.fillDrawer();
  });
})();
