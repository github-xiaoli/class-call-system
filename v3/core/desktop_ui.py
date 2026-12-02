"""Python 原生界面（pywin32 / win32gui）—— 按《Python 界面清单》实现。

包含：
  01 启动动画 SplashWindow
  02 叫号弹窗（右下角大字）
  03 文本消息弹窗
  04 远程控制提示弹窗
  05 软件面板（叫号记录）
  06 升级提示气泡 + 升级窗口
  07 启动失败 / 致命错误窗口
  08 系统托盘
  09 公共绘制辅助（字体 / 居中 / 图标）

约定：
- 所有窗口都在主线程的消息循环里创建（`DesktopUI.run()`），其他线程只往队列里丢命令；
- 没有 pywin32 时自动降级为空实现，不影响网页功能。
"""
from __future__ import annotations

import math
import os
import queue
import threading
import time

try:
    import win32api
    import win32con
    import win32gui

    HAS_WIN32 = True
except Exception:  # noqa: BLE001  （非 Windows / 没装 pywin32）
    HAS_WIN32 = False

APP_TITLE = "班级叫号器"
FACE = "微软雅黑"

# ---------------------------------------------------------------- 09 公共辅助
if HAS_WIN32:
    WHITE = win32api.RGB(255, 255, 255)
    BG = win32api.RGB(246, 249, 255)
    BLUE = win32api.RGB(42, 91, 215)
    LIGHT = win32api.RGB(226, 232, 240)
    TEXT = win32api.RGB(29, 36, 55)
    MUTED = win32api.RGB(107, 117, 144)
    GREEN = win32api.RGB(0, 150, 60)
    RED = win32api.RGB(220, 38, 38)
else:  # 占位，避免导入即崩
    WHITE = BG = BLUE = LIGHT = TEXT = MUTED = GREEN = RED = 0

ID_STATUS = 301
POP_CLOSE = 201
TRAY_MSG = (win32con.WM_APP + 1) if HAS_WIN32 else 0
TICK_MSG = (win32con.WM_APP + 2) if HAS_WIN32 else 0


def _set_timer(hwnd, ms: int) -> None:
    """定一个 1 号定时器（pywin32 没导出 SetTimer，直接用 user32）。"""
    try:
        import ctypes

        ctypes.windll.user32.SetTimer(hwnd, 1, int(ms), None)
    except Exception:  # noqa: BLE001
        pass


def _kill_timer(hwnd) -> None:
    try:
        import ctypes

        ctypes.windll.user32.KillTimer(hwnd, 1)
    except Exception:  # noqa: BLE001
        pass


def _make_font(height: int, weight: int = 400, italic: int = 0):
    """创建微软雅黑字体（pywin32 新版没有 CreateFont，用 LOGFONT + CreateFontIndirect）。"""
    lf = win32gui.LOGFONT()
    lf.lfHeight = -int(height)
    lf.lfWidth = 0
    lf.lfWeight = int(weight)
    lf.lfItalic = int(italic)
    lf.lfUnderline = 0
    lf.lfStrikeOut = 0
    lf.lfCharSet = win32con.DEFAULT_CHARSET
    lf.lfOutPrecision = win32con.OUT_DEFAULT_PRECIS
    lf.lfClipPrecision = win32con.CLIP_DEFAULT_PRECIS
    lf.lfQuality = win32con.CLEARTYPE_QUALITY
    lf.lfPitchAndFamily = win32con.DEFAULT_PITCH | win32con.FF_DONTCARE
    lf.lfFaceName = FACE
    return win32gui.CreateFontIndirect(lf)


def _center_pos(w: int, h: int) -> tuple[int, int]:
    try:
        rect = win32gui.SystemParametersInfo(win32con.SPI_GETWORKAREA)
        left, top, right, bottom = rect
    except Exception:  # noqa: BLE001
        left, top, right, bottom = 0, 0, win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)
    return left + (right - left - w) // 2, top + (bottom - top - h) // 2


def _corner_pos(w: int, h: int, margin: int = 24) -> tuple[int, int]:
    right = win32api.GetSystemMetrics(0)
    bottom = win32api.GetSystemMetrics(1)
    return right - w - margin, bottom - h - margin - 48


def _ensure_ico(data_dir: str) -> str:
    """把 static/icon.png 转成 .ico 给托盘用（没有就返回空串）。"""
    ico = os.path.join(data_dir, "cc-tray.ico")
    if os.path.exists(ico) and os.path.getsize(ico) > 0:
        return ico
    try:
        from PIL import Image

        src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "static", "icon.png")
        if not os.path.exists(src):
            return ""
        img = Image.open(src).convert("RGBA")
        img.save(ico, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
        return ico
    except Exception:  # noqa: BLE001
        return ""


def _register(cls_name: str, proc) -> str:
    hinst = win32api.GetModuleHandle(None)
    wc = win32gui.WNDCLASS()
    wc.hInstance = hinst
    wc.lpszClassName = cls_name
    wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
    wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
    wc.hbrBackground = win32gui.CreateSolidBrush(BG)
    wc.lpfnWndProc = proc
    try:
        win32gui.RegisterClass(wc)
    except Exception:  # noqa: BLE001  已注册过
        pass
    return cls_name


def _draw_text(hdc, text, rect, font, color, flags=None):
    old = win32gui.SelectObject(hdc, font)
    win32gui.SetTextColor(hdc, color)
    win32gui.SetBkMode(hdc, win32con.TRANSPARENT)
    win32gui.DrawText(
        hdc, text or "", -1, rect,
        flags if flags is not None else (win32con.DT_LEFT | win32con.DT_WORDBREAK | win32con.DT_NOPREFIX),
    )
    win32gui.SelectObject(hdc, old)


def _fill(hdc, rect, color):
    brush = win32gui.CreateSolidBrush(color)
    win32gui.FillRect(hdc, rect, brush)
    win32gui.DeleteObject(brush)


# ------------------------------------------------------------- 01 启动动画
class SplashWindow:
    """居中置顶不可关闭：左边转圈，右边三行（标题 / 启动中 / 状态）。"""

    W, H = 560, 190
    CLS = "CQTSplashClass"

    def __init__(self):
        self._hwnd = None
        self._status_hwnd = None
        self._angle = 0.0
        self._fonts = {}
        self._pens = {}
        self._q: queue.Queue = queue.Queue()
        self._thread = None
        self._shown = threading.Event()

    # -------- 主线程用
    def show(self, timeout: float = 5.0):
        if not HAS_WIN32:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="splash")
        self._thread.start()
        self._shown.wait(timeout)

    def set_status(self, text: str):
        self._q.put(("status", str(text)))

    def close(self):
        self._q.put(("close", None))
        if self._thread:
            self._thread.join(3)

    # -------- 动画线程
    def _run(self):
        try:
            _register(self.CLS, self._wnd_proc)
            self._create()
            win32gui.ShowWindow(self._hwnd, win32con.SW_SHOW)
            win32gui.UpdateWindow(self._hwnd)
            self._shown.set()
            last = 0.0
            while self._drain():
                try:
                    win32gui.PumpWaitingMessages()
                except Exception:  # noqa: BLE001
                    pass
                now = time.time()
                if now - last >= 0.06:
                    last = now
                    self._angle = (self._angle + 12) % 360
                    if self._hwnd and win32gui.IsWindow(self._hwnd):
                        win32gui.InvalidateRect(self._hwnd, (30, 48, 122, 142), True)
                time.sleep(0.005)
        finally:
            self._cleanup()

    def _drain(self) -> bool:
        try:
            while True:
                kind, val = self._q.get_nowait()
                if kind == "status" and self._status_hwnd:
                    win32gui.SetWindowText(self._status_hwnd, val)
                elif kind == "close":
                    return False
        except queue.Empty:
            pass
        return True

    def _create(self):
        self._fonts = {"title": _make_font(34, 700), "sub": _make_font(19, 400, 1),
                       "status": _make_font(19)}
        self._pens = {"track": win32gui.CreatePen(win32con.PS_SOLID, 7, LIGHT),
                      "arc": win32gui.CreatePen(win32con.PS_SOLID, 7, BLUE)}
        hinst = win32api.GetModuleHandle(None)
        x, y = _center_pos(self.W, self.H)
        self._hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW, self.CLS, APP_TITLE,
            win32con.WS_POPUP | win32con.WS_BORDER, x, y, self.W, self.H, 0, 0, hinst, None,
        )
        for cid, text, rect, font in (
            (302, APP_TITLE, (158, 24, 400, 46), "title"),
            (303, "启动中…", (158, 76, 400, 30), "sub"),
        ):
            hwnd = win32gui.CreateWindowEx(
                0, "STATIC", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.SS_LEFT,
                rect[0], rect[1], rect[2], rect[3], self._hwnd, cid, hinst, None,
            )
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, self._fonts[font], True)
        self._status_hwnd = win32gui.CreateWindowEx(
            0, "STATIC", "正在准备…",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.SS_LEFT,
            158, 112, 380, 56, self._hwnd, ID_STATUS, hinst, None,
        )
        win32gui.SendMessage(self._status_hwnd, win32con.WM_SETFONT, self._fonts["status"], True)

    def _cleanup(self):
        try:
            if self._hwnd and win32gui.IsWindow(self._hwnd):
                win32gui.DestroyWindow(self._hwnd)
        except Exception:  # noqa: BLE001
            pass
        self._hwnd = None
        for obj in list(self._fonts.values()) + list(self._pens.values()):
            try:
                win32gui.DeleteObject(obj)
            except Exception:  # noqa: BLE001
                pass
        self._fonts = {}
        self._pens = {}

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                cx, cy, r = 78, 95, 36
                old_pen = win32gui.SelectObject(hdc, self._pens["track"])
                old_brush = win32gui.SelectObject(hdc, win32gui.GetStockObject(win32con.NULL_BRUSH))
                win32gui.Ellipse(hdc, cx - r, cy - r, cx + r, cy + r)
                win32gui.SelectObject(hdc, self._pens["arc"])
                a1, a2 = math.radians(self._angle), math.radians(self._angle + 280)
                win32gui.Arc(
                    hdc, cx - r, cy - r, cx + r, cy + r,
                    int(cx + r * math.cos(a1)), int(cy + r * math.sin(a1)),
                    int(cx + r * math.cos(a2)), int(cy + r * math.sin(a2)),
                )
                win32gui.SelectObject(hdc, old_brush)
                win32gui.SelectObject(hdc, old_pen)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_CTLCOLORSTATIC:
            win32gui.SetTextColor(wparam, TEXT)
            win32gui.SetBkMode(wparam, win32con.TRANSPARENT)
            return win32gui.GetStockObject(win32con.WHITE_BRUSH)
        if msg == win32con.WM_CLOSE:
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# --------------------------------------------------------- 02/03/04 弹窗家族
class CardPopup:
    """右下角/右上角的小卡片。子类只负责 paint 内容和停留时长。"""

    CLS = "CQTCardClass"
    W, H = 430, 190
    STAY_MS = 9000
    CORNER = "br"     # br = 右下角，tr = 右上角

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.data: dict = {}
        self.fonts: dict = {}

    # ---- 主线程
    def show(self, data: dict):
        self.data = data or {}
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.InvalidateRect(self.hwnd, None, True)
            _set_timer(self.hwnd, self.STAY_MS)
            return
        hinst = win32api.GetModuleHandle(None)
        if self.CORNER == "br":
            x, y = _corner_pos(self.W, self.H)
        else:
            x, y = win32api.GetSystemMetrics(0) - self.W - 24, 24
        ex = win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
        self.hwnd = win32gui.CreateWindowEx(
            ex, self.CLS, APP_TITLE, win32con.WS_POPUP, x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {
            "num": _make_font(46, 700),
            "name": _make_font(24, 700),
            "line": _make_font(17),
            "tag": _make_font(15),
        }
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
        if self.STAY_MS:
            _set_timer(self.hwnd, self.STAY_MS)

    def close(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            _kill_timer(self.hwnd)
            win32gui.DestroyWindow(self.hwnd)
        self.hwnd = None

    # ---- 绘制
    def paint(self, hdc):
        _fill(hdc, (0, 0, self.W, self.H), WHITE)
        _fill(hdc, (0, 0, self.W, 4), BLUE)
        self.paint_body(hdc)

    def paint_body(self, hdc):
        raise NotImplementedError

    # ---- 消息
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                self.paint(hdc)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_TIMER:
            self.close()
            return 0
        if msg == win32con.WM_LBUTTONDOWN:
            self.ui.on_popup_click(self)
            self.close()
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


class CallPopup(CardPopup):
    """02 叫号弹窗：学号大字 + 姓名 + 老师/备注。"""

    W, H = 460, 200
    STAY_MS = 12000

    def paint_body(self, hdc):
        d = self.data
        _draw_text(hdc, "叫号", (22, 16, 120, 30), self.fonts["tag"], MUTED)
        _draw_text(hdc, str(d.get("number", "")), (20, 34, 200, 96), self.fonts["num"], GREEN)
        _draw_text(hdc, str(d.get("name", "")), (210, 44, 440, 96), self.fonts["name"], BLUE)
        line = "到 %s 办公室" % (d.get("teacher") or "老师")
        _draw_text(hdc, line, (22, 104, 440, 132), self.fonts["line"], TEXT)
        if d.get("note"):
            _draw_text(hdc, "备注：" + str(d["note"]), (22, 132, 440, 160), self.fonts["line"], MUTED)
        _draw_text(hdc, str(d.get("ts", ""))[:19], (22, 162, 440, 186), self.fonts["tag"], MUTED)


class MessagePopup(CardPopup):
    """03 文本消息弹窗。"""

    W, H = 460, 190
    STAY_MS = 15000

    def paint_body(self, hdc):
        _draw_text(hdc, "文本消息", (22, 16, 200, 34), self.fonts["tag"], MUTED)
        _draw_text(hdc, str(self.data.get("text", "")), (22, 44, 438, 150), self.fonts["name"], TEXT)
        if self.data.get("teacher"):
            _draw_text(hdc, "来自 " + str(self.data["teacher"]), (22, 152, 438, 178),
                       self.fonts["tag"], MUTED)


class RemotePopup(CardPopup):
    """04 远程控制提示：右上角一条，直到控制结束才消失。"""

    W, H = 400, 120
    STAY_MS = 0
    CORNER = "tr"

    def show(self, data: dict):
        super().show(data)
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            _kill_timer(self.hwnd)               # 不自动消失

    def paint_body(self, hdc):
        _fill(hdc, (0, 0, self.W, 4), RED)
        _draw_text(hdc, "正在远程控制", (20, 20, 380, 52), self.fonts["name"], RED)
        who = str(self.data.get("who") or "手机")
        _draw_text(hdc, "%s 正在操作这台电脑的画面与鼠标" % who, (20, 56, 380, 104),
                   self.fonts["line"], TEXT)


# --------------------------------------------------------------- 07 错误窗口
class ErrorWindow:
    CLS = "CQTErrorClass"
    W, H = 620, 340

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.data = {"cause": "", "solution": ""}
        self.fonts = {}

    def show(self, cause: str, solution: str):
        self.data = {"cause": str(cause), "solution": str(solution)}
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.SetForegroundWindow(self.hwnd)
            win32gui.InvalidateRect(self.hwnd, None, True)
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _center_pos(self.W, self.H)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, self.CLS, "启动失败 · " + APP_TITLE,
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"title": _make_font(26, 700), "line": _make_font(17), "btn": _make_font(17)}
        for cid, text, rect in (
            (401, "复制原因", (330, 292, 110, 32)),
            (402, "确定", (452, 292, 140, 32)),
        ):
            hwnd = win32gui.CreateWindowEx(
                0, "BUTTON", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
                rect[0], rect[1], rect[2], rect[3], self.hwnd, cid, hinst, None,
            )
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, self.fonts["btn"], True)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        win32gui.UpdateWindow(self.hwnd)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 6), RED)
                _draw_text(hdc, "启动失败", (24, 20, 560, 56), self.fonts["title"], RED)
                _draw_text(hdc, "原因", (24, 66, 560, 88), self.fonts["line"], MUTED)
                _draw_text(hdc, self.data["cause"], (24, 88, 580, 170), self.fonts["line"], TEXT)
                _draw_text(hdc, "可以试试", (24, 176, 560, 198), self.fonts["line"], MUTED)
                _draw_text(hdc, self.data["solution"], (24, 198, 580, 282), self.fonts["line"], TEXT)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            if cid == 401:
                win32gui.OpenClipboard(hwnd)
                win32gui.EmptyClipboard()
                win32gui.SetClipboardData(
                    win32con.CF_UNICODETEXT, self.data["cause"] + "\n" + self.data["solution"]
                )
                win32gui.CloseClipboard()
                return 0
            if cid == 402:
                win32gui.DestroyWindow(hwnd)
                self.hwnd = None
                return 0
        if msg == win32con.WM_CLOSE:
            win32gui.DestroyWindow(hwnd)
            self.hwnd = None
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# ------------------------------------------------------------- 06/05 面板/升级
class PanelWindow:
    """05 软件面板：叫号记录列表 + 几个按钮。"""

    CLS = "CQTPanelClass"
    W, H = 470, 470

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.fonts = {}

    def show(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(self.hwnd)
            self.refresh()
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _corner_pos(self.W, self.H, 24)
        self.hwnd = win32gui.CreateWindowEx(
            0, self.CLS, APP_TITLE + " · 记录",
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"line": _make_font(16), "btn": _make_font(15)}
        self._list = win32gui.CreateWindowEx(
            0, "LISTBOX", "",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_VSCROLL
            | win32con.LBS_NOINTEGRALHEIGHT | win32con.LBS_NOTIFY,
            16, 48, self.W - 32, 330, self.hwnd, 501, hinst, None,
        )
        win32gui.SendMessage(self._list, win32con.WM_SETFONT, self.fonts["line"], True)
        for cid, text, rect in (
            (502, "打开网页", (16, 396, 110, 34)),
            (503, "网页看记录", (132, 396, 130, 34)),
            (504, "隐藏", (268, 396, 84, 34)),
            (505, "退出", (358, 396, 96, 34)),
        ):
            hwnd = win32gui.CreateWindowEx(
                0, "BUTTON", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
                rect[0], rect[1], rect[2], rect[3], self.hwnd, cid, hinst, None,
            )
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, self.fonts["btn"], True)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        self.refresh()

    def refresh(self):
        if not (self.hwnd and win32gui.IsWindow(self.hwnd)):
            return
        win32gui.SendMessage(self._list, win32con.LB_RESETCONTENT, 0, 0)
        for rec in self.ui.records()[:80]:
            text = "%s  %s号 %s%s" % (
                str(rec.get("ts", ""))[5:16], rec.get("number", ""), rec.get("name", ""),
                ("  " + rec["note"]) if rec.get("note") else "",
            )
            win32gui.SendMessage(self._list, win32con.LB_ADDSTRING, 0, text)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 4), BLUE)
                _draw_text(hdc, "叫号记录", (16, 14, 300, 40), self.fonts["btn"], TEXT)
                _draw_text(hdc, self.ui.status_line(), (16, 372, self.W - 32, 396),
                           self.fonts["btn"], MUTED)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            if cid == 502:
                self.ui.open_url()
            elif cid == 503:
                self.ui.open_url("/logs")
            elif cid == 504:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            elif cid == 505:
                self.ui.quit()
            return 0
        if msg == win32con.WM_CLOSE:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


class UpdateWindow:
    """06 升级窗口：进度条 + 说明。"""

    CLS = "CQTUpdateClass"
    W, H = 520, 260

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.pct = 0
        self.detail = ""
        self.fonts = {}

    def show(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.SetForegroundWindow(self.hwnd)
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _center_pos(self.W, self.H)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, self.CLS, "软件升级 · " + APP_TITLE,
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"title": _make_font(22, 700), "line": _make_font(16),
                      "btn": _make_font(15)}
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        win32gui.UpdateWindow(self.hwnd)

    def set_progress(self, pct: int, detail: str = ""):
        self.pct = max(0, min(100, int(pct)))
        if detail:
            self.detail = detail
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.InvalidateRect(self.hwnd, None, True)

    def close(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)
        self.hwnd = None

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 4), BLUE)
                _draw_text(hdc, "正在升级", (22, 18, 400, 48), self.fonts["title"], TEXT)
                _draw_text(hdc, self.detail or "准备中…", (22, 78, 480, 130),
                           self.fonts["line"], MUTED)
                bar = (22, 150, self.W - 44, 176)
                _fill(hdc, bar, LIGHT)
                _fill(hdc, (22, 150, 22 + int((self.W - 44) * self.pct / 100), 176), BLUE)
                _draw_text(hdc, "%d%%" % self.pct, (22, 186, self.W - 44, 214),
                           self.fonts["line"], TEXT)
                _draw_text(hdc, "升级完成后软件会自动重启，网页会自动恢复。",
                           (22, 214, self.W - 44, 240), self.fonts["line"], MUTED)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_CLOSE:
            win32gui.DestroyWindow(hwnd)
            self.hwnd = None
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# ------------------------------------------------------------------ 主门面
class DesktopUI:
    """所有界面的入口。非 Windows / 无 pywin32 时全部降级为空操作。"""

    def __init__(self, data_dir: str, port: int = 8848, get_records=None, get_status=None):
        self.data_dir = data_dir
        self.port = port
        self._get_records = get_records or (lambda: [])
        self._get_status = get_status or (lambda: "")
        self._q: queue.Queue = queue.Queue()
        self._tray_hwnd = None
        self._hicon = None
        self._splash: SplashWindow | None = None
        self._call: CallPopup | None = None
        self._msg: MessagePopup | None = None
        self._remote: RemotePopup | None = None
        self._panel: PanelWindow | None = None
        self._error: ErrorWindow | None = None
        self._update: UpdateWindow | None = None
        self._running = False
        self._quit_cb = None

    # ---------------------------------------------------------------- 对外
    def records(self):
        try:
            return self._get_records()
        except Exception:  # noqa: BLE001
            return []

    def status_line(self) -> str:
        try:
            return self._get_status()
        except Exception:  # noqa: BLE001
            return ""

    def on_quit(self, cb):
        self._quit_cb = cb

    def open_url(self, path: str = "/"):
        try:
            import webbrowser

            webbrowser.open("http://127.0.0.1:%d%s" % (self.port, path))
        except Exception:  # noqa: BLE001
            pass

    # -------- 01 启动动画
    def show_splash(self):
        if not HAS_WIN32:
            return
        try:
            self._splash = SplashWindow()
            self._splash.show()
        except Exception:  # noqa: BLE001
            self._splash = None

    def splash_status(self, text: str):
        if self._splash:
            self._splash.set_status(text)

    def close_splash(self):
        if self._splash:
            try:
                self._splash.close()
            finally:
                self._splash = None

    # -------- 02/03/04 弹窗
    def notify_call(self, record: dict):
        self._q.put(("call", record))

    def show_message_popup(self, text: str, teacher: str = ""):
        self._q.put(("message", {"text": text, "teacher": teacher}))

    def show_remote_popup(self, who: str = "手机"):
        self._q.put(("remote", {"who": who}))

    def close_remote_popup(self):
        self._q.put(("remote_close", None))

    def on_popup_click(self, popup):
        self.open_url("/logs")

    # -------- 05 面板
    def show_panel(self):
        self._q.put(("panel", None))

    def refresh_panel(self):
        self._q.put(("panel_refresh", None))

    # -------- 06 升级
    def notify_update_toast(self, text: str):
        self._q.put(("update_toast", text))

    def show_update_window(self):
        self._q.put(("update_open", None))

    def set_update_progress(self, pct: int, detail: str = ""):
        self._q.put(("update_progress", (pct, detail)))

    def close_update_window(self):
        self._q.put(("update_close", None))

    # -------- 07 错误
    def notify_error(self, cause: str, solution: str):
        self._q.put(("error", (cause, solution)))

    # -------- 08 托盘 / 主循环
    def run(self):
        if not HAS_WIN32:
            # 没有原生界面时，退化成「挂住主线程」，网页照常工作
            self._running = True
            while self._running:
                time.sleep(0.5)
            return
        self._running = True
        self._register_classes()
        self._create_tray()
        last_tick = time.time()
        while self._running:
            try:
                win32gui.PumpWaitingMessages()
            except Exception:  # noqa: BLE001
                pass
            self._drain()
            if time.time() - last_tick > 1.0:
                last_tick = time.time()
                self._tick()
            time.sleep(0.01)
        self._cleanup()

    def quit(self):
        self._q.put(("quit", None))

    # ------------------------------------------------------------- 内部实现
    def _register_classes(self):
        _register(CallPopup.CLS, self._popup_dispatch)
        _register(RemotePopup.CLS, self._popup_dispatch)
        _register(SplashWindow.CLS, lambda *a: 0)
        _register("CQTTrayClass", self._tray_proc)

    def _popup_dispatch(self, hwnd, msg, wparam, lparam):
        for popup in (self._call, self._msg, self._remote):
            if popup and popup.hwnd == hwnd:
                return popup.wnd_proc(hwnd, msg, wparam, lparam)
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _drain(self):
        try:
            while True:
                kind, val = self._q.get_nowait()
                try:
                    self._handle(kind, val)
                except Exception as exc:  # noqa: BLE001  单个界面出错不影响其它功能
                    print("[界面] 处理 %s 失败：%s" % (kind, exc))
        except queue.Empty:
            pass

    def _handle(self, kind: str, val):
        if kind == "call":
            if self._call is None:
                self._call = CallPopup(self)
            self._call.show(val or {})
        elif kind == "message":
            if self._msg is None:
                self._msg = MessagePopup(self)
            self._msg.show(val or {})
        elif kind == "remote":
            if self._remote is None:
                self._remote = RemotePopup(self)
            self._remote.show(val or {})
        elif kind == "remote_close":
            if self._remote:
                self._remote.close()
        elif kind == "panel":
            if self._panel is None:
                self._panel = PanelWindow(self)
            self._panel.show()
        elif kind == "panel_refresh":
            if self._panel:
                self._panel.refresh()
        elif kind == "error":
            if self._error is None:
                self._error = ErrorWindow(self)
            self._error.show(*val)
        elif kind == "update_check":
            import threading as _th

            def _check():
                try:
                    from .updater import UPDATER

                    st = UPDATER.check()
                    if st.get("phase") == "found":
                        latest = st.get("latest") or {}
                        self.notify_update_toast("发现新版本 %s，点我去升级" % latest.get("version", ""))
                    else:
                        self._q.put(("info", "已经是最新版本（%s）" % st.get("current", "")))
                except Exception as exc:  # noqa: BLE001
                    self._q.put(("info", "检查更新失败：%s" % exc))

            _th.Thread(target=_check, daemon=True).start()
        elif kind == "info":
            try:
                win32gui.MessageBox(self._tray_hwnd, str(val), APP_TITLE, win32con.MB_OK)
            except Exception:  # noqa: BLE001
                pass
        elif kind == "update_toast":
            self._note = val
            if self._panel:
                self._panel.refresh()
            self.show_update_window()
        elif kind == "update_open":
            if self._update is None:
                self._update = UpdateWindow(self)
            self._update.show()
        elif kind == "update_progress":
            if self._update is None:
                self._update = UpdateWindow(self)
                self._update.show()
            self._update.set_progress(val[0], val[1])
        elif kind == "update_close":
            if self._update:
                self._update.close()
        elif kind == "quit":
            if self._quit_cb:
                try:
                    self._quit_cb()
                except Exception:  # noqa: BLE001
                    pass
            self._running = False

    def _tick(self):
        """每秒刷新面板标题（错误次数、主机名等）。"""
        if self._panel and self._panel.hwnd and win32gui.IsWindow(self._panel.hwnd):
            win32gui.InvalidateRect(self._panel.hwnd, (0, 360, PanelWindow.W, 400), True)

    # -------- 托盘
    def _create_tray(self):
        hinst = win32api.GetModuleHandle(None)
        self._tray_hwnd = win32gui.CreateWindowEx(
            0, "CQTTrayClass", APP_TITLE, win32con.WS_POPUP, 0, 0, 0, 0, 0, 0, hinst, None,
        )
        ico = _ensure_ico(self.data_dir)
        try:
            self._hicon = win32gui.LoadImage(
                0, ico, win32con.IMAGE_ICON, 0, 0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            ) if ico else win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        except Exception:  # noqa: BLE001
            self._hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        tip = APP_TITLE
        try:
            from .config import CONFIG

            if CONFIG.get("hostname"):
                tip = "%s · %s" % (APP_TITLE, CONFIG.get("hostname"))
        except Exception:  # noqa: BLE001
            pass
        nid = (self._tray_hwnd, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
               TRAY_MSG, self._hicon, tip)
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except Exception:  # noqa: BLE001
            pass

    def _tray_proc(self, hwnd, msg, wparam, lparam):
        if msg == TRAY_MSG:
            if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                self.show_panel()
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_tray_menu()
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_tray_menu(self):
        """托盘右键菜单：常用入口都放这里，不用再开浏览器翻。"""
        menu = win32gui.CreatePopupMenu()
        items = [
            (701, "打开主界面"),
            (702, "班级监控"),
            (703, "名条管理"),
            (704, "文件传输"),
            (705, "设备管理"),
            (0, None),
            (710, "显示/隐藏记录面板"),
            (711, "查看运行日志"),
            (712, "显示 PIN 与主机名"),
            (0, None),
            (720, "检查更新…"),
            (721, "重启软件"),
            (0, None),
            (730, "退出"),
        ]
        for cid, text in items:
            if cid == 0:
                win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, None)
            else:
                win32gui.AppendMenu(menu, win32con.MF_STRING, cid, text)
        pos = win32gui.GetCursorPos()
        try:
            win32gui.SetForegroundWindow(self._tray_hwnd)
        except Exception:  # noqa: BLE001
            pass
        cid = win32gui.TrackPopupMenu(
            menu, win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON | win32con.TPM_RETURNCMD,
            pos[0], pos[1], 0, self._tray_hwnd, None,
        )
        win32gui.PostMessage(self._tray_hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)
        if cid:
            self.tray_action(cid)

    def tray_action(self, cid: int) -> None:
        """菜单动作（单独抽出来，方便测试与网页复用）。"""
        if cid == 701:
            self.open_url("/")
        elif cid == 702:
            self.open_url("/monitor")
        elif cid == 703:
            self.open_url("/roster")
        elif cid == 704:
            self.open_url("/files")
        elif cid == 705:
            self.open_url("/devices")
        elif cid == 710:
            if self._panel and self._panel.hwnd and win32gui.IsWindowVisible(self._panel.hwnd):
                win32gui.ShowWindow(self._panel.hwnd, win32con.SW_HIDE)
            else:
                self.show_panel()
        elif cid == 711:
            self.open_url("/logs")
        elif cid == 712:
            self._show_pin_info()
        elif cid == 720:
            self._q.put(("update_check", None))
        elif cid == 721:
            self._restart()
        elif cid == 730:
            self.quit()

    def _show_pin_info(self) -> None:
        """把 PIN / 主机名 / 设备识别码弹出来，顺便复制到剪贴板。"""
        try:
            from .config import CONFIG
            from .device import machine_code
            from .pin import PIN

            hostname = CONFIG.get("hostname") or "—"
            code = CONFIG.get("device_code") or machine_code()
            text = (
                "本机主机名：%s\n"
                "PIN 码：%s\n"
                "设备识别码：%s\n\n"
                "手机在校外打开 https://classcaller.pages.dev\n"
                "输入上面的主机名 + PIN 即可连接。" % (hostname, PIN.plain(), code)
            )
            try:
                win32gui.OpenClipboard(self._tray_hwnd)
                win32gui.EmptyClipboard()
                win32gui.SetClipboardData(win32con.CF_UNICODETEXT, text)
                win32gui.CloseClipboard()
            except Exception:  # noqa: BLE001
                pass
            win32gui.MessageBox(self._tray_hwnd, text, APP_TITLE + " · 连接信息",
                                win32con.MB_OK | win32con.MB_ICONINFORMATION)
        except Exception as exc:  # noqa: BLE001
            print("[托盘] 显示连接信息失败：", exc)

    def _restart(self) -> None:
        """重启软件：交给 run.py 的看门狗。"""
        import os as _os

        if win32gui.MessageBox(self._tray_hwnd, "确定重启班级叫号器吗？",
                               APP_TITLE, win32con.MB_YESNO | win32con.MB_ICONQUESTION) != win32con.IDYES:
            return
        _os._exit(3)

    def _cleanup(self):
        try:
            if self._hwnd and win32gui.IsWindow(self._hwnd):
                win32gui.DestroyWindow(self._hwnd)
        except Exception:  # noqa: BLE001
            pass
        self._hwnd = None
        for obj in list(self._fonts.values()) + list(self._pens.values()):
            try:
                win32gui.DeleteObject(obj)
            except Exception:  # noqa: BLE001
                pass
        self._fonts = {}
        self._pens = {}

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                cx, cy, r = 78, 95, 36
                old_pen = win32gui.SelectObject(hdc, self._pens["track"])
                old_brush = win32gui.SelectObject(hdc, win32gui.GetStockObject(win32con.NULL_BRUSH))
                win32gui.Ellipse(hdc, cx - r, cy - r, cx + r, cy + r)
                win32gui.SelectObject(hdc, self._pens["arc"])
                a1, a2 = math.radians(self._angle), math.radians(self._angle + 280)
                win32gui.Arc(
                    hdc, cx - r, cy - r, cx + r, cy + r,
                    int(cx + r * math.cos(a1)), int(cy + r * math.sin(a1)),
                    int(cx + r * math.cos(a2)), int(cy + r * math.sin(a2)),
                )
                win32gui.SelectObject(hdc, old_brush)
                win32gui.SelectObject(hdc, old_pen)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_CTLCOLORSTATIC:
            win32gui.SetTextColor(wparam, TEXT)
            win32gui.SetBkMode(wparam, win32con.TRANSPARENT)
            return win32gui.GetStockObject(win32con.WHITE_BRUSH)
        if msg == win32con.WM_CLOSE:
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# --------------------------------------------------------- 02/03/04 弹窗家族
class CardPopup:
    """右下角/右上角的小卡片。子类只负责 paint 内容和停留时长。"""

    CLS = "CQTCardClass"
    W, H = 430, 190
    STAY_MS = 9000
    CORNER = "br"     # br = 右下角，tr = 右上角

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.data: dict = {}
        self.fonts: dict = {}

    # ---- 主线程
    def show(self, data: dict):
        self.data = data or {}
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.InvalidateRect(self.hwnd, None, True)
            _set_timer(self.hwnd, self.STAY_MS)
            return
        hinst = win32api.GetModuleHandle(None)
        if self.CORNER == "br":
            x, y = _corner_pos(self.W, self.H)
        else:
            x, y = win32api.GetSystemMetrics(0) - self.W - 24, 24
        ex = win32con.WS_EX_TOPMOST | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
        self.hwnd = win32gui.CreateWindowEx(
            ex, self.CLS, APP_TITLE, win32con.WS_POPUP, x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {
            "num": _make_font(46, 700),
            "name": _make_font(24, 700),
            "line": _make_font(17),
            "tag": _make_font(15),
        }
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
        if self.STAY_MS:
            _set_timer(self.hwnd, self.STAY_MS)

    def close(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            _kill_timer(self.hwnd)
            win32gui.DestroyWindow(self.hwnd)
        self.hwnd = None

    # ---- 绘制
    def paint(self, hdc):
        _fill(hdc, (0, 0, self.W, self.H), WHITE)
        _fill(hdc, (0, 0, self.W, 4), BLUE)
        self.paint_body(hdc)

    def paint_body(self, hdc):
        raise NotImplementedError

    # ---- 消息
    def wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                self.paint(hdc)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_TIMER:
            self.close()
            return 0
        if msg == win32con.WM_LBUTTONDOWN:
            self.ui.on_popup_click(self)
            self.close()
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


class CallPopup(CardPopup):
    """02 叫号弹窗：学号大字 + 姓名 + 老师/备注。"""

    W, H = 460, 200
    STAY_MS = 12000

    def paint_body(self, hdc):
        d = self.data
        _draw_text(hdc, "叫号", (22, 16, 120, 30), self.fonts["tag"], MUTED)
        _draw_text(hdc, str(d.get("number", "")), (20, 34, 200, 96), self.fonts["num"], GREEN)
        _draw_text(hdc, str(d.get("name", "")), (210, 44, 440, 96), self.fonts["name"], BLUE)
        line = "到 %s 办公室" % (d.get("teacher") or "老师")
        _draw_text(hdc, line, (22, 104, 440, 132), self.fonts["line"], TEXT)
        if d.get("note"):
            _draw_text(hdc, "备注：" + str(d["note"]), (22, 132, 440, 160), self.fonts["line"], MUTED)
        _draw_text(hdc, str(d.get("ts", ""))[:19], (22, 162, 440, 186), self.fonts["tag"], MUTED)


class MessagePopup(CardPopup):
    """03 文本消息弹窗。"""

    W, H = 460, 190
    STAY_MS = 15000

    def paint_body(self, hdc):
        _draw_text(hdc, "文本消息", (22, 16, 200, 34), self.fonts["tag"], MUTED)
        _draw_text(hdc, str(self.data.get("text", "")), (22, 44, 438, 150), self.fonts["name"], TEXT)
        if self.data.get("teacher"):
            _draw_text(hdc, "来自 " + str(self.data["teacher"]), (22, 152, 438, 178),
                       self.fonts["tag"], MUTED)


class RemotePopup(CardPopup):
    """04 远程控制提示：右上角一条，直到控制结束才消失。"""

    W, H = 400, 120
    STAY_MS = 0
    CORNER = "tr"

    def show(self, data: dict):
        super().show(data)
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            _kill_timer(self.hwnd)               # 不自动消失

    def paint_body(self, hdc):
        _fill(hdc, (0, 0, self.W, 4), RED)
        _draw_text(hdc, "正在远程控制", (20, 20, 380, 52), self.fonts["name"], RED)
        who = str(self.data.get("who") or "手机")
        _draw_text(hdc, "%s 正在操作这台电脑的画面与鼠标" % who, (20, 56, 380, 104),
                   self.fonts["line"], TEXT)


# --------------------------------------------------------------- 07 错误窗口
class ErrorWindow:
    CLS = "CQTErrorClass"
    W, H = 620, 340

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.data = {"cause": "", "solution": ""}
        self.fonts = {}

    def show(self, cause: str, solution: str):
        self.data = {"cause": str(cause), "solution": str(solution)}
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.SetForegroundWindow(self.hwnd)
            win32gui.InvalidateRect(self.hwnd, None, True)
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _center_pos(self.W, self.H)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, self.CLS, "启动失败 · " + APP_TITLE,
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"title": _make_font(26, 700), "line": _make_font(17), "btn": _make_font(17)}
        for cid, text, rect in (
            (401, "复制原因", (330, 292, 110, 32)),
            (402, "确定", (452, 292, 140, 32)),
        ):
            hwnd = win32gui.CreateWindowEx(
                0, "BUTTON", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
                rect[0], rect[1], rect[2], rect[3], self.hwnd, cid, hinst, None,
            )
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, self.fonts["btn"], True)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        win32gui.UpdateWindow(self.hwnd)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 6), RED)
                _draw_text(hdc, "启动失败", (24, 20, 560, 56), self.fonts["title"], RED)
                _draw_text(hdc, "原因", (24, 66, 560, 88), self.fonts["line"], MUTED)
                _draw_text(hdc, self.data["cause"], (24, 88, 580, 170), self.fonts["line"], TEXT)
                _draw_text(hdc, "可以试试", (24, 176, 560, 198), self.fonts["line"], MUTED)
                _draw_text(hdc, self.data["solution"], (24, 198, 580, 282), self.fonts["line"], TEXT)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            if cid == 401:
                win32gui.OpenClipboard(hwnd)
                win32gui.EmptyClipboard()
                win32gui.SetClipboardData(
                    win32con.CF_UNICODETEXT, self.data["cause"] + "\n" + self.data["solution"]
                )
                win32gui.CloseClipboard()
                return 0
            if cid == 402:
                win32gui.DestroyWindow(hwnd)
                self.hwnd = None
                return 0
        if msg == win32con.WM_CLOSE:
            win32gui.DestroyWindow(hwnd)
            self.hwnd = None
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# ------------------------------------------------------------- 06/05 面板/升级
class PanelWindow:
    """05 软件面板：叫号记录列表 + 几个按钮。"""

    CLS = "CQTPanelClass"
    W, H = 470, 470

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.fonts = {}

    def show(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(self.hwnd)
            self.refresh()
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _corner_pos(self.W, self.H, 24)
        self.hwnd = win32gui.CreateWindowEx(
            0, self.CLS, APP_TITLE + " · 记录",
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"line": _make_font(16), "btn": _make_font(15)}
        self._list = win32gui.CreateWindowEx(
            0, "LISTBOX", "",
            win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_VSCROLL
            | win32con.LBS_NOINTEGRALHEIGHT | win32con.LBS_NOTIFY,
            16, 48, self.W - 32, 330, self.hwnd, 501, hinst, None,
        )
        win32gui.SendMessage(self._list, win32con.WM_SETFONT, self.fonts["line"], True)
        for cid, text, rect in (
            (502, "打开网页", (16, 396, 110, 34)),
            (503, "网页看记录", (132, 396, 130, 34)),
            (504, "隐藏", (268, 396, 84, 34)),
            (505, "退出", (358, 396, 96, 34)),
        ):
            hwnd = win32gui.CreateWindowEx(
                0, "BUTTON", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
                rect[0], rect[1], rect[2], rect[3], self.hwnd, cid, hinst, None,
            )
            win32gui.SendMessage(hwnd, win32con.WM_SETFONT, self.fonts["btn"], True)
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        self.refresh()

    def refresh(self):
        if not (self.hwnd and win32gui.IsWindow(self.hwnd)):
            return
        win32gui.SendMessage(self._list, win32con.LB_RESETCONTENT, 0, 0)
        for rec in self.ui.records()[:80]:
            text = "%s  %s号 %s%s" % (
                str(rec.get("ts", ""))[5:16], rec.get("number", ""), rec.get("name", ""),
                ("  " + rec["note"]) if rec.get("note") else "",
            )
            win32gui.SendMessage(self._list, win32con.LB_ADDSTRING, 0, text)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 4), BLUE)
                _draw_text(hdc, "叫号记录", (16, 14, 300, 40), self.fonts["btn"], TEXT)
                _draw_text(hdc, self.ui.status_line(), (16, 372, self.W - 32, 396),
                           self.fonts["btn"], MUTED)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_COMMAND:
            cid = win32api.LOWORD(wparam)
            if cid == 502:
                self.ui.open_url()
            elif cid == 503:
                self.ui.open_url("/logs")
            elif cid == 504:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            elif cid == 505:
                self.ui.quit()
            return 0
        if msg == win32con.WM_CLOSE:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


class UpdateWindow:
    """06 升级窗口：进度条 + 说明。"""

    CLS = "CQTUpdateClass"
    W, H = 520, 260

    def __init__(self, ui: "DesktopUI"):
        self.ui = ui
        self.hwnd = None
        self.pct = 0
        self.detail = ""
        self.fonts = {}

    def show(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.SetForegroundWindow(self.hwnd)
            return
        _register(self.CLS, self._wnd_proc)
        hinst = win32api.GetModuleHandle(None)
        x, y = _center_pos(self.W, self.H)
        self.hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOPMOST, self.CLS, "软件升级 · " + APP_TITLE,
            win32con.WS_POPUP | win32con.WS_BORDER | win32con.WS_SYSMENU,
            x, y, self.W, self.H, 0, 0, hinst, None,
        )
        self.fonts = {"title": _make_font(22, 700), "line": _make_font(16),
                      "btn": _make_font(15)}
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOW)
        win32gui.UpdateWindow(self.hwnd)

    def set_progress(self, pct: int, detail: str = ""):
        self.pct = max(0, min(100, int(pct)))
        if detail:
            self.detail = detail
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.InvalidateRect(self.hwnd, None, True)

    def close(self):
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)
        self.hwnd = None

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_PAINT:
            hdc, ps = win32gui.BeginPaint(hwnd)
            try:
                _fill(hdc, (0, 0, self.W, self.H), WHITE)
                _fill(hdc, (0, 0, self.W, 4), BLUE)
                _draw_text(hdc, "正在升级", (22, 18, 400, 48), self.fonts["title"], TEXT)
                _draw_text(hdc, self.detail or "准备中…", (22, 78, 480, 130),
                           self.fonts["line"], MUTED)
                bar = (22, 150, self.W - 44, 176)
                _fill(hdc, bar, LIGHT)
                _fill(hdc, (22, 150, 22 + int((self.W - 44) * self.pct / 100), 176), BLUE)
                _draw_text(hdc, "%d%%" % self.pct, (22, 186, self.W - 44, 214),
                           self.fonts["line"], TEXT)
                _draw_text(hdc, "升级完成后软件会自动重启，网页会自动恢复。",
                           (22, 214, self.W - 44, 240), self.fonts["line"], MUTED)
            finally:
                win32gui.EndPaint(hwnd, ps)
            return 0
        if msg == win32con.WM_CLOSE:
            win32gui.DestroyWindow(hwnd)
            self.hwnd = None
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


# ------------------------------------------------------------------ 主门面
class DesktopUI:
    """所有界面的入口。非 Windows / 无 pywin32 时全部降级为空操作。"""

    def __init__(self, data_dir: str, port: int = 8848, get_records=None, get_status=None):
        self.data_dir = data_dir
        self.port = port
        self._get_records = get_records or (lambda: [])
        self._get_status = get_status or (lambda: "")
        self._q: queue.Queue = queue.Queue()
        self._tray_hwnd = None
        self._hicon = None
        self._splash: SplashWindow | None = None
        self._call: CallPopup | None = None
        self._msg: MessagePopup | None = None
        self._remote: RemotePopup | None = None
        self._panel: PanelWindow | None = None
        self._error: ErrorWindow | None = None
        self._update: UpdateWindow | None = None
        self._running = False
        self._quit_cb = None

    # ---------------------------------------------------------------- 对外
    def records(self):
        try:
            return self._get_records()
        except Exception:  # noqa: BLE001
            return []

    def status_line(self) -> str:
        try:
            return self._get_status()
        except Exception:  # noqa: BLE001
            return ""

    def on_quit(self, cb):
        self._quit_cb = cb

    def open_url(self, path: str = "/"):
        try:
            import webbrowser

            webbrowser.open("http://127.0.0.1:%d%s" % (self.port, path))
        except Exception:  # noqa: BLE001
            pass

    # -------- 01 启动动画
    def show_splash(self):
        if not HAS_WIN32:
            return
        try:
            self._splash = SplashWindow()
            self._splash.show()
        except Exception:  # noqa: BLE001
            self._splash = None

    def splash_status(self, text: str):
        if self._splash:
            self._splash.set_status(text)

    def close_splash(self):
        if self._splash:
            try:
                self._splash.close()
            finally:
                self._splash = None

    # -------- 02/03/04 弹窗
    def notify_call(self, record: dict):
        self._q.put(("call", record))

    def show_message_popup(self, text: str, teacher: str = ""):
        self._q.put(("message", {"text": text, "teacher": teacher}))

    def show_remote_popup(self, who: str = "手机"):
        self._q.put(("remote", {"who": who}))

    def close_remote_popup(self):
        self._q.put(("remote_close", None))

    def on_popup_click(self, popup):
        self.open_url("/logs")

    # -------- 05 面板
    def show_panel(self):
        self._q.put(("panel", None))

    def refresh_panel(self):
        self._q.put(("panel_refresh", None))

    # -------- 06 升级
    def notify_update_toast(self, text: str):
        self._q.put(("update_toast", text))

    def show_update_window(self):
        self._q.put(("update_open", None))

    def set_update_progress(self, pct: int, detail: str = ""):
        self._q.put(("update_progress", (pct, detail)))

    def close_update_window(self):
        self._q.put(("update_close", None))

    # -------- 07 错误
    def notify_error(self, cause: str, solution: str):
        self._q.put(("error", (cause, solution)))

    # -------- 08 托盘 / 主循环
    def run(self):
        if not HAS_WIN32:
            # 没有原生界面时，退化成「挂住主线程」，网页照常工作
            self._running = True
            while self._running:
                time.sleep(0.5)
            return
        self._running = True
        self._register_classes()
        self._create_tray()
        last_tick = time.time()
        while self._running:
            try:
                win32gui.PumpWaitingMessages()
            except Exception:  # noqa: BLE001
                pass
            self._drain()
            if time.time() - last_tick > 1.0:
                last_tick = time.time()
                self._tick()
            time.sleep(0.01)
        self._cleanup()

    def quit(self):
        self._q.put(("quit", None))

    # ------------------------------------------------------------- 内部实现
    def _register_classes(self):
        _register(CallPopup.CLS, self._popup_dispatch)
        _register(RemotePopup.CLS, self._popup_dispatch)
        _register(SplashWindow.CLS, lambda *a: 0)
        _register("CQTTrayClass", self._tray_proc)

    def _popup_dispatch(self, hwnd, msg, wparam, lparam):
        for popup in (self._call, self._msg, self._remote):
            if popup and popup.hwnd == hwnd:
                return popup.wnd_proc(hwnd, msg, wparam, lparam)
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _drain(self):
        try:
            while True:
                kind, val = self._q.get_nowait()
                try:
                    self._handle(kind, val)
                except Exception as exc:  # noqa: BLE001  单个界面出错不影响其它功能
                    print("[界面] 处理 %s 失败：%s" % (kind, exc))
        except queue.Empty:
            pass

    def _handle(self, kind: str, val):
        if kind == "call":
            if self._call is None:
                self._call = CallPopup(self)
            self._call.show(val or {})
        elif kind == "message":
            if self._msg is None:
                self._msg = MessagePopup(self)
            self._msg.show(val or {})
        elif kind == "remote":
            if self._remote is None:
                self._remote = RemotePopup(self)
            self._remote.show(val or {})
        elif kind == "remote_close":
            if self._remote:
                self._remote.close()
        elif kind == "panel":
            if self._panel is None:
                self._panel = PanelWindow(self)
            self._panel.show()
        elif kind == "panel_refresh":
            if self._panel:
                self._panel.refresh()
        elif kind == "error":
            if self._error is None:
                self._error = ErrorWindow(self)
            self._error.show(*val)
        elif kind == "update_check":
            import threading as _th

            def _check():
                try:
                    from .updater import UPDATER

                    st = UPDATER.check()
                    if st.get("phase") == "found":
                        latest = st.get("latest") or {}
                        self.notify_update_toast("发现新版本 %s，点我去升级" % latest.get("version", ""))
                    else:
                        self._q.put(("info", "已经是最新版本（%s）" % st.get("current", "")))
                except Exception as exc:  # noqa: BLE001
                    self._q.put(("info", "检查更新失败：%s" % exc))

            _th.Thread(target=_check, daemon=True).start()
        elif kind == "info":
            try:
                win32gui.MessageBox(self._tray_hwnd, str(val), APP_TITLE, win32con.MB_OK)
            except Exception:  # noqa: BLE001
                pass
        elif kind == "update_toast":
            self._note = val
            if self._panel:
                self._panel.refresh()
            self.show_update_window()
        elif kind == "update_open":
            if self._update is None:
                self._update = UpdateWindow(self)
            self._update.show()
        elif kind == "update_progress":
            if self._update is None:
                self._update = UpdateWindow(self)
                self._update.show()
            self._update.set_progress(val[0], val[1])
        elif kind == "update_close":
            if self._update:
                self._update.close()
        elif kind == "quit":
            if self._quit_cb:
                try:
                    self._quit_cb()
                except Exception:  # noqa: BLE001
                    pass
            self._running = False

    def _tick(self):
        """每秒刷新面板标题（错误次数、主机名等）。"""
        if self._panel and self._panel.hwnd and win32gui.IsWindow(self._panel.hwnd):
            win32gui.InvalidateRect(self._panel.hwnd, (0, 360, PanelWindow.W, 400), True)

    # -------- 托盘
    def _create_tray(self):
        hinst = win32api.GetModuleHandle(None)
        self._tray_hwnd = win32gui.CreateWindowEx(
            0, "CQTTrayClass", APP_TITLE, win32con.WS_POPUP, 0, 0, 0, 0, 0, 0, hinst, None,
        )
        ico = _ensure_ico(self.data_dir)
        try:
            self._hicon = win32gui.LoadImage(
                0, ico, win32con.IMAGE_ICON, 0, 0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            ) if ico else win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        except Exception:  # noqa: BLE001
            self._hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        tip = APP_TITLE
        try:
            from .config import CONFIG

            if CONFIG.get("hostname"):
                tip = "%s · %s" % (APP_TITLE, CONFIG.get("hostname"))
        except Exception:  # noqa: BLE001
            pass
        nid = (self._tray_hwnd, 0, win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
               TRAY_MSG, self._hicon, tip)
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except Exception:  # noqa: BLE001
            pass

    def _tray_proc(self, hwnd, msg, wparam, lparam):
        if msg == TRAY_MSG:
            if lparam in (win32con.WM_LBUTTONUP, win32con.WM_LBUTTONDBLCLK):
                self.show_panel()
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_tray_menu()
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_tray_menu(self):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, 601, "显示/隐藏记录面板")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 602, "打开网页界面")
        win32gui.AppendMenu(menu, win32con.MF_STRING, 603, "查看运行日志")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, None)
        win32gui.AppendMenu(menu, win32con.MF_STRING, 604, "检查更新")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, None)
        win32gui.AppendMenu(menu, win32con.MF_STRING, 605, "退出")
        pos = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self._tray_hwnd)
        cid = win32gui.TrackPopupMenu(
            menu, win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON | win32con.TPM_RETURNCMD,
            pos[0], pos[1], 0, self._tray_hwnd, None,
        )
        win32gui.PostMessage(self._tray_hwnd, win32con.WM_NULL, 0, 0)
        if cid == 601:
            if self._panel and self._panel.hwnd and win32gui.IsWindowVisible(self._panel.hwnd):
                win32gui.ShowWindow(self._panel.hwnd, win32con.SW_HIDE)
            else:
                self.show_panel()
        elif cid == 602:
            self.open_url("/")
        elif cid == 603:
            self.open_url("/logs")
        elif cid == 604:
            self._q.put(("update_check", None))
        elif cid == 605:
            self.quit()

    def _cleanup(self):
        try:
            if self._tray_hwnd:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._tray_hwnd, 0))
        except Exception:  # noqa: BLE001
            pass
        for popup in (self._call, self._msg, self._remote):
            if popup:
                popup.close()


DESKTOP: DesktopUI | None = None


def get_desktop() -> DesktopUI | None:
    return DESKTOP


def init_desktop(data_dir: str, port: int, get_records=None, get_status=None) -> DesktopUI:
    global DESKTOP
    DESKTOP = DesktopUI(data_dir, port, get_records, get_status)
    return DESKTOP


# ---- 业务代码直接调这几个，没有原生界面时全部是空操作 ----
def notify_call(record: dict) -> None:
    if DESKTOP:
        try:
            DESKTOP.notify_call(record)
        except Exception:  # noqa: BLE001
            pass


def notify_message(text: str, teacher: str = "") -> None:
    if DESKTOP:
        try:
            DESKTOP.show_message_popup(text, teacher)
        except Exception:  # noqa: BLE001
            pass


def remote_on(who: str = "手机") -> None:
    if DESKTOP:
        try:
            DESKTOP.show_remote_popup(who)
        except Exception:  # noqa: BLE001
            pass


def remote_off() -> None:
    if DESKTOP:
        try:
            DESKTOP.close_remote_popup()
        except Exception:  # noqa: BLE001
            pass


def notify_error(cause: str, solution: str) -> None:
    if DESKTOP:
        try:
            DESKTOP.notify_error(cause, solution)
        except Exception:  # noqa: BLE001
            pass
