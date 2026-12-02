"""桌面能力：抓屏 + 输入注入。

抓屏用 mss（快、不弹提示），JPEG 编码用 Pillow；输入用 pynput。
两者都是「按需初始化」：没人看监控就不开线程、不占资源。
"""
from __future__ import annotations

import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor

QUALITY = {
    # 手机端画质档位：宽上限, JPEG 质量
    "smooth": (1024, 62),
    "standard": (1600, 72),
    "hd": (2560, 82),
}


class Screen:
    """单线程 executor + thread-local 的 mss 句柄。

    mss 的对象不能跨线程用；用固定一个线程抓屏最省事，也避免和 pynput 抢。
    """

    def __init__(self):
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="screen")
        self._local = threading.local()
        self._lock = threading.Lock()

    def _mss(self):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            import mss

            sct = mss.mss()
            self._local.sct = sct
        return sct

    def _grab(self, quality: str) -> tuple[object, int, int]:
        """抓一帧，返回 (BGRA ndarray, w, h)。给 JPEG 和 WebRTC 视频轨共用。"""
        import mss  # noqa: F401  确保依赖在子线程里已导入

        import numpy as np
        from PIL import Image

        sct = self._mss()
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        max_w, _q = QUALITY.get(quality, QUALITY["standard"])
        if img.width > max_w:
            ratio = max_w / float(img.width)
            img = img.resize((max_w, int(img.height * ratio)), Image.BILINEAR)
        arr = np.asarray(img.convert("RGBA"))  # HxWx4, RGBA
        # WebRTC 要 BGRA（小端 RGBA 也就是 BGRA 通道序），转一下
        bgra = arr[..., [2, 1, 0, 3]]
        return np.ascontiguousarray(bgra), img.width, img.height

    def frame(self, quality: str = "standard"):
        """给 aiortc 用的原始帧（BGRA）。"""
        return self._pool.submit(self._grab, quality).result(timeout=10)

    def jpeg(self, quality: str = "standard") -> tuple[bytes, int, int]:
        def _jpeg():
            arr, w, h = self._grab(quality)
            import io

            from PIL import Image

            _max_w, q = QUALITY.get(quality, QUALITY["standard"])
            img = Image.frombytes("RGBA", (w, h), arr.data, "raw", "BGRA")
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=q, optimize=False)
            return buf.getvalue(), w, h

        return self._pool.submit(_jpeg).result(timeout=10)

    def size(self) -> dict:
        def _size():
            sct = self._mss()
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            return {"width": mon["width"], "height": mon["height"]}

        return self._pool.submit(_size).result(timeout=5)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False)


class Input:
    """把归一化坐标（0~1）和按键事件翻译成真实的系统输入。"""

    _SPECIAL = {
        "enter": "enter",
        "esc": "esc",
        "escape": "esc",
        "tab": "tab",
        "space": "space",
        "backspace": "backspace",
        "delete": "delete",
        "up": "up",
        "down": "down",
        "left": "left",
        "right": "right",
        "home": "home",
        "end": "end",
        "pageup": "page_up",
        "pagedown": "page_down",
        "win": "cmd",
        "ctrl": "ctrl",
        "alt": "alt",
        "shift": "shift",
        "f1": "f1", "f2": "f2", "f3": "f3", "f4": "f4", "f5": "f5",
        "f6": "f6", "f7": "f7", "f8": "f8", "f9": "f9", "f10": "f10",
        "f11": "f11", "f12": "f12",
        "volumeup": "media_volume_up",
        "volumedown": "media_volume_down",
        "mute": "media_volume_mute",
        "playpause": "media_play_pause",
    }

    def __init__(self):
        self._screen = None
        self._lock = threading.Lock()

    def _screen_size(self) -> tuple[int, int]:
        if self._screen is None:
            sct_mod = getattr(threading.current_thread(), "_sct", None)
            if sct_mod is None:
                import mss

                sct_mod = mss.mss()
                threading.current_thread()._sct = sct_mod
            mon = sct_mod.monitors[1] if len(sct_mod.monitors) > 1 else sct_mod.monitors[0]
            self._screen = (mon["width"], mon["height"])
        return self._screen

    def _px(self, x: float, y: float) -> tuple[int, int]:
        w, h = self._screen_size()
        return int(max(0.0, min(1.0, float(x))) * (w - 1)), int(
            max(0.0, min(1.0, float(y))) * (h - 1)
        )

    def handle(self, ev: dict) -> dict:
        from pynput.keyboard import Controller as KbController, Key
        from pynput.mouse import Button, Controller as MouseController

        kind = (ev or {}).get("type", "")
        with self._lock:
            mouse = MouseController()
            if kind in ("move", "down", "up", "click"):
                x, y = self._px(ev.get("x", 0), ev.get("y", 0))
                if kind == "move":
                    mouse.position = (x, y)
                else:
                    mouse.position = (x, y)
                    btn = Button.left
                    if ev.get("button") == "right":
                        btn = Button.right
                    elif ev.get("button") == "middle":
                        btn = Button.middle
                    if kind == "click":
                        mouse.click(btn, 1)
                    elif kind == "down":
                        mouse.press(btn)
                    else:
                        mouse.release(btn)
                return {"ok": True}
            if kind == "scroll":
                dx = int(ev.get("dx", 0))
                dy = int(ev.get("dy", 0))
                mouse.scroll(dx, dy)
                return {"ok": True}
            if kind == "text":
                text = str(ev.get("text", ""))[:400]
                if text:
                    KbController().type(text)
                return {"ok": True}
            if kind == "key":
                name = str(ev.get("name", "")).lower()
                kb = KbController()
                key = self._SPECIAL.get(name)
                if key is None and len(name) == 1:
                    if ev.get("action") == "up":
                        kb.release(name)
                    else:
                        kb.press(name) if ev.get("action") == "down" else kb.type(name)
                    return {"ok": True}
                if key is None:
                    return {"ok": False, "error": "不认识的按键：%s" % name}
                attr = getattr(Key, key, None)
                if attr is None:
                    return {"ok": False, "error": "系统不支持按键：%s" % name}
                if ev.get("action") == "up":
                    kb.release(attr)
                elif ev.get("action") == "down":
                    kb.press(attr)
                else:
                    kb.press(attr)
                    kb.release(attr)
                return {"ok": True}
            return {"ok": False, "error": "未知输入类型：%s" % kind}

    def combo(self, keys: list[str]) -> dict:
        """按组合键，例如 ["ctrl","alt","delete"]。"""
        from pynput.keyboard import Controller as KbController, Key

        kb = KbController()
        resolved = []
        for k in keys or []:
            attr = getattr(Key, self._SPECIAL.get(str(k).lower(), ""), None)
            if attr is not None:
                resolved.append(attr)
        try:
            for k in resolved:
                kb.press(k)
            return {"ok": True}
        finally:
            for k in reversed(resolved):
                kb.release(k)


SCREEN = Screen()
INPUT = Input()


def wait_ready(seconds: float = 0.0) -> None:
    if seconds > 0:
        time.sleep(seconds)
