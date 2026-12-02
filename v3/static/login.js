/* PIN 登录页 */
(() => {
  const boxes = Array.from(document.querySelectorAll("#pin-boxes .box"));
  const msgBox = document.getElementById("login-msg");
  const btn = document.getElementById("btn-login");
  let digits = "";
  let busy = false;

  function paint() {
    boxes.forEach((b, i) => {
      b.textContent = digits[i] ? "•" : "";
      b.className = "box" + (digits[i] ? " filled" : "") + (i === digits.length ? " cursor" : "");
    });
  }

  function showMsg(text, kind) {
    msgBox.textContent = text || "";
    msgBox.className = "login-msg" + (text ? " show " + (kind || "err") : "");
  }

  function press(k) {
    if (busy) return;
    if (k === "clear") digits = "";
    else if (k === "back") digits = digits.slice(0, -1);
    else if (digits.length < 6) digits += k;
    paint();
    if (digits.length === 6) setTimeout(submit, 120);
  }

  async function submit() {
    if (busy || digits.length < 6) return;
    busy = true;
    btn.disabled = true;
    btn.textContent = "验证中…";
    showMsg("");
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: digits }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        showMsg(data.error || "PIN 码不正确");
        digits = "";
        paint();
        return;
      }
      const next = new URLSearchParams(location.search).get("next") || "/";
      location.href = next.startsWith("/") ? next : "/";
    } catch (e) {
      showMsg("网络异常，请重试");
    } finally {
      busy = false;
      btn.disabled = false;
      btn.textContent = "进入";
    }
  }

  document.getElementById("pin-pad").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-k]");
    if (b) press(b.dataset.k);
  });
  btn.addEventListener("click", submit);
  document.addEventListener("keydown", (e) => {
    if (e.key >= "0" && e.key <= "9") press(e.key);
    else if (e.key === "Backspace") press("back");
    else if (e.key === "Enter") submit();
    else if (e.key === "Escape") press("clear");
  });

  paint();
})();
