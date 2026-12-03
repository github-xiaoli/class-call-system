/* 叫号主界面 */
(() => {
  const { $, api, toast, esc } = CC;
  let ccStatusTimer = null;
  const state = { roster: [], calls: [], selected: { number: "", name: "" }, teacher: "", digits: "" };
  let docKeysBound = false;   // document 上的键盘监听只挂一次

  /* ---------------------------------------------------------------- 状态条 */
  /** 元素可能已被界面移除，安全赋值，避免整页报错 */
  function setText(id, v) {
    const el = $(id);
    if (el) el.textContent = v;
  }

  async function loadStatus() {
    try {
      const s = await api("status");
      setText("call-count", s.call_count);
      setText("today-count", s.today_count);
      setText("roster-count", s.roster_count);
      const dot = $("status-dot");
      if (dot) dot.className = "dot " + (s.lan_ips && s.lan_ips.length ? "ok" : "err");
      state.teacher = s.teacher || state.teacher;
      const chip = $("chip-name");
      // 和原版界面保持一致：本机就写「PIN」，校外写着「已连接」
      if (chip) chip.textContent = CC.state.remote ? "已连接" : "PIN";
      if (chip) chip.title = s.hostname ? "主机名 " + s.hostname : "内网服务与 PIN";
    } catch (e) {
      $("status-dot").className = "dot err";
    }
  }

  /* ------------------------------------------------------------------ 名条 */
  async function loadRoster() {
    try {
      const d = await api("roster.list");
      state.roster = d.roster || [];
    } catch (e) { state.roster = []; }
    $("roster-count").textContent = state.roster.length;
    renderRoster();
  }

  function renderRoster() {
    const kw = ($("search").value || "").trim().toLowerCase();
    const ul = $("student-list");
    ul.innerHTML = "";
    const hit = state.roster.filter((s) => !kw
      || String(s.number).toLowerCase().includes(kw)
      || String(s.name).toLowerCase().includes(kw));
    $("list-empty").classList.toggle("hidden", hit.length > 0);
    $("list-empty").textContent = state.roster.length
      ? "没有匹配的学生" : "暂无学生，请到「名条管理」导入 CSV 或手动添加";
    const frag = document.createDocumentFragment();
    hit.forEach((s) => {
      const li = document.createElement("li");
      li.className = "student-row";
      li.innerHTML = '<span class="num">' + esc(s.number) + '</span><span class="nm">' + esc(s.name) + '</span>';
      li.addEventListener("click", () => select(s.number, s.name));
      frag.appendChild(li);
    });
    ul.appendChild(frag);
  }

  /** 清空「这次输入」：大输入框、当前叫号、已选姓名一起归零 */
  function resetDraft() {
    state.digits = "";
    state.selected = { number: "", name: "" };
    const disp = $("num-display");
    if (disp) disp.textContent = "";
    const selN = $("sel-number");
    if (selN) selN.textContent = "—";
    const selM = $("sel-name");
    if (selM) selM.textContent = "—";
  }

  function select(number, name) {
    state.selected = { number: number, name: name };
    state.digits = String(number);
    $("num-display").textContent = state.digits;
    $("sel-number").textContent = number || "—";
    $("sel-name").textContent = name || "—";
  }

  function updateSelectedDisplay() {
    $("num-display").textContent = state.digits;
    const hit = state.roster.find((s) => String(s.number) === String(state.digits));
    state.selected = { number: state.digits, name: hit ? hit.name : "" };
    $("sel-number").textContent = state.digits || "—";
    $("sel-name").textContent = (hit && hit.name) || (state.digits ? "（名条里没有这个学号）" : "—");
  }

  function pressKey(k) {
    if (k === "clear") state.digits = "";
    else if (k === "back") state.digits = state.digits.slice(0, -1);
    else if (state.digits.length < 12) state.digits += k;
    updateSelectedDisplay();
  }

  /* ------------------------------------------------------------------ 叫号 */
  async function doCall(force) {
    const number = state.digits.trim();
    if (!number) { toast("请输入或选择学号"); return; }
    const btn = $("btn-call");
    btn.disabled = true;
    try {
      const d = await api("call", {
        number: number,
        name: state.selected.name || "",
        note: $("note").value.trim(),
        teacher: state.teacher,
        force: !!force,
      });
      const banner = $("call-banner");
      banner.textContent = d.phrase;
      banner.classList.remove("flash");
      void banner.offsetWidth;
      banner.classList.add("flash");
      // 这两个计数已从界面移除，元素可能不存在，安全赋值
      setText("call-count", d.call_count);
      setText("today-count", d.today_count);
      toast("已叫号：" + d.name);
      // 叫完一位就把「这次输入」整组清掉：学号 + 备注 + 当前叫号显示，
      // 否则下一位会把上一位的备注一起带出去。
      resetDraft();
      const noteEl = $("note");
      if (noteEl) noteEl.value = "";
      loadCalls();
    } catch (e) {
      if (e.code === "duplicate" && !force) {
        if (confirm(e.message + "\n\n点“确定”继续叫号，点“取消”返回。")) {
          return doCall(true);
        }
      } else {
        toast(e.message);
      }
    } finally {
      btn.disabled = false;
    }
  }

  async function sendMessage() {
    const box = $("msg-text");
    const btn = $("btn-send-msg");
    const text = (box.value || "").trim();
    if (!text) { toast("请输入消息内容"); return; }
    // 先清空再发：手机上 RPC 偶尔回得慢，等回复再清会有「发了但框里还留着」的错觉，
    // 用户再点一次就报错。失败了再把内容放回去。
    box.value = "";
    if (btn) btn.disabled = true;
    try {
      await api("message.send", { text: text, teacher: state.teacher });
      toast("消息已发送，电脑端将语音读出");
    } catch (e) {
      box.value = text;
      toast("发送失败：" + e.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ------------------------------------------------------------------ 记录 */
  async function loadCalls() {
    try {
      const d = await api("calls.list", { limit: 200 });
      state.calls = d.calls || [];
      $("call-total").textContent = d.total || 0;
    } catch (e) { state.calls = []; }
    renderCalls();
  }

  function renderCalls() {
    const ul = $("call-list");
    ul.innerHTML = "";
    $("call-list-empty").classList.toggle("hidden", state.calls.length > 0);
    const frag = document.createDocumentFragment();
    state.calls.forEach((c) => {
      const li = document.createElement("li");
      li.className = "call-row";
      const tail = [c.name, c.note, c.teacher].filter(Boolean).map(esc).join(" · ");
      li.innerHTML =
        '<span class="ct">' + esc((c.ts || "").slice(11, 16)) + "</span>" +
        '<span class="cn">' + esc(c.number) + "</span>" +
        '<span class="cp">' + tail + "</span>";
      frag.appendChild(li);
    });
    ul.appendChild(frag);
  }

  /* ------------------------------------------------------------ 老师 / 全屏 */
  async function saveTeacher() {
    const name = ($("teacher-name").value || "").trim();
    state.teacher = name;
    try {
      await api("settings.set", { teacher: name });
      localStorage.setItem("cc_teacher", name);
      toast("老师名称已保存：" + (name || "（空）"));
      loadStatus();
    } catch (e) { toast("保存失败：" + e.message); }
  }

  function toggleFullscreen() {
    if (document.body.classList.contains("fs")) {
      document.body.classList.remove("fs");
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    } else {
      document.body.classList.add("fs");
      document.documentElement.requestFullscreen().catch(() => {});
    }
  }

  /* -------------------------------------------------------------------- 绑定 */
  function bind() {
    $("numpad").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-k]");
      if (btn) pressKey(btn.dataset.k);
    });
    $("btn-call").addEventListener("click", () => doCall(false));
    $("search").addEventListener("input", renderRoster);
    $("btn-refresh-calls").addEventListener("click", loadCalls);
    $("btn-clear-calls").addEventListener("click", async () => {
      if (!confirm("确定清空全部叫号记录吗？")) return;
      try {
        await api("calls.clear");
        await loadCalls();
        loadStatus();
        toast("叫号记录已清空");
      } catch (e) { toast("清空失败：" + e.message); }
    });
    $("btn-send-msg").addEventListener("click", sendMessage);
    $("msg-text").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); sendMessage(); }
    });
    $("btn-save-teacher").addEventListener("click", saveTeacher);
    $("teacher-name").addEventListener("change", saveTeacher);
    $("btn-fullscreen").addEventListener("click", toggleFullscreen);
    // 键盘输入：0-9 直接录入学号，退格删除，Esc/Delete 清空，回车叫号。
    // 注意：bind() 每次进页面都会跑一遍，所以 document 上的监听只挂一次（docKeysBound），
    // 否则按一个数字会被追加好几次。
    if (!docKeysBound) {
      docKeysBound = true;
      document.addEventListener("keydown", (e) => {
        const el = document.activeElement;
        const tag = (el && el.tagName) || "";
        const inField = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (el && el.isContentEditable);
        if (inField) {
          // 在输入框里打字时只接管 F11，其它交给输入框自己
          if (e.key === "F11") { e.preventDefault(); toggleFullscreen(); }
          return;
        }
        if (e.ctrlKey || e.altKey || e.metaKey) return;   // 别抢 Ctrl+C 之类的快捷键
        if (/^[0-9]$/.test(e.key)) { pressKey(e.key); e.preventDefault(); return; }
        if (e.key === "Backspace") { pressKey("back"); e.preventDefault(); return; }
        if (e.key === "Delete" || e.key === "Escape") { pressKey("clear"); e.preventDefault(); return; }
        if (e.key === "Enter" || e.key === "NumpadEnter") { doCall(false); e.preventDefault(); return; }
        if (e.key === "F11") { e.preventDefault(); toggleFullscreen(); }
      });
    }
    document.querySelectorAll(".numpad button").forEach((b) => b.setAttribute("type", "button"));
  }

  async function init() {
    bind();
    const cached = localStorage.getItem("cc_teacher");
    if (cached) { state.teacher = cached; $("teacher-name").value = cached; }
    await CC.session();
    await loadStatus();
    if (!$("teacher-name").value) $("teacher-name").value = state.teacher || "";
    await loadRoster();
    await loadCalls();
    CC.fillDrawer();
    ccStatusTimer = setInterval(loadStatus, 30000);
    $("btn-fullscreen").focus();
  }

  registerPage("index", {
  async init() {
    // 进来时也复位一次：DOM 是新渲染的，变量必须跟着归零，
    // 否则会出现「输入框空的、变量里还留着上次的学号」，一点叫号就误叫。
    resetDraft();
    await init();
  },
  destroy() {
    if (ccStatusTimer) { clearInterval(ccStatusTimer); ccStatusTimer = null; }
    resetDraft();
  },
});
})();
