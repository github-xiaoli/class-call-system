"""语音播报：提示音 + 叫号语音。

三条路，按可靠程度退让：
1. edge-tts（联网，微软「晓晓」等自然语音）——音质最好，教室有网就用它；
2. comtypes 调系统 SAPI（离线，系统自带中文发音人）——断网也能叫号；
3. PowerShell 的 System.Speech（离线兜底）——comtypes 没装时用。

播放用 Windows 的 MCI（winmm），不引入 pygame 之类的大依赖。
所有播报都在一个工作线程里排队执行，避免两句话叠在一起听不清。
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from .config import DATA_DIR, CONFIG

CACHE_DIR = DATA_DIR / "tts-cache"
SOUND_DIR = DATA_DIR / "sounds"

_VOICES = {
    "zh-CN-XiaoxiaoNeural": "晓晓（女，亲和，推荐）",
    "zh-CN-YunxiNeural": "云希（男，清亮）",
    "zh-CN-YunjianNeural": "云健（男，浑厚）",
    "zh-CN-XiaoyiNeural": "晓伊（女，活泼）",
    "zh-CN-YunyangNeural": "云扬（男，播音）",
    "zh-CN-liaoning-XiaobeiNeural": "晓北（女，东北）",
}


def voice_options() -> list[dict]:
    return [{"id": k, "name": v} for k, v in _VOICES.items()]


# --------------------------------------------------------------------- 播放
def _mci(cmd: str) -> int:
    try:
        return ctypes.windll.winmm.mciSendStringW(cmd, None, 0, None)
    except (AttributeError, OSError):
        return -1


def play_file(path: str | Path) -> bool:
    """用 MCI 播一个音频文件；失败返回 False。"""
    path = str(path)
    if not os.path.exists(path):
        return False
    _mci("close ccplay")
    if _mci('open "%s" type mpegvideo alias ccplay' % path) != 0:
        if _mci('open "%s" alias ccplay' % path) != 0:
            return False
    _mci("play ccplay wait")
    _mci("close ccplay")
    return True


def beep() -> None:
    try:
        import winsound

        winsound.PlaySound("SystemNotification", winsound.SND_ALIAS | winsound.SND_ASYNC)
    except Exception:  # noqa: BLE001
        pass


def set_system_volume(percent: int) -> bool:
    """调系统主音量；没装 pycaw 就静默跳过。"""
    try:
        from ctypes import POINTER, cast

        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        iface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = cast(iface, POINTER(IAudioEndpointVolume))
        vol.SetMasterVolumeLevelScalar(max(0.0, min(1.0, percent / 100.0)), None)
        del comtypes
        return True
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------- 合成器
def _edge_tts(text: str, voice: str, rate: int) -> Path | None:
    """联网合成，结果按内容缓存，重复叫同一个学生不用重新合成。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(("%s|%s|%s" % (voice, rate, text)).encode("utf-8")).hexdigest()[:20]
    out = CACHE_DIR / ("%s.mp3" % key)
    if out.exists() and out.stat().st_size > 512:
        return out
    try:
        import asyncio

        import edge_tts
    except ImportError:
        return None

    async def _run():
        comm = edge_tts.Communicate(
            text, voice, rate=("%+d%%" % rate) if rate else "+0%"
        )
        await comm.save(str(out))

    try:
        asyncio.run(_run())
    except Exception:  # noqa: BLE001
        if out.exists():
            out.unlink(missing_ok=True)
        return None
    return out if out.exists() and out.stat().st_size > 512 else None


def _sapi_speak(text: str) -> bool:
    """离线：优先 comtypes 直调 SAPI，退到 PowerShell。"""
    try:
        import comtypes.client

        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        voice.Speak(text)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:
        safe = text.replace('"', "'")
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 0; $s.Speak([Console]::In.ReadToEnd())"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            input=text,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        del safe
        return True
    except Exception:  # noqa: BLE001
        return False


class Speaker:
    """单线程语音队列。"""

    def __init__(self):
        self._q: queue.Queue = queue.Queue(maxsize=32)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._busy = False
        # 对外钩子：开始念一段文字时通知（界面靠它让弹窗和语音同步）
        self.on_start = None    # callable(text)
        self.on_idle = None     # callable()，队列念完时触发

    def _ensure(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="tts", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            job = self._q.get()
            if job is None:
                return
            text, cfg, prompt = job
            self._busy = True
            notified = False
            try:
                if prompt:
                    self._prompt_sound(cfg)
                if cfg.get("volume_enabled"):
                    set_system_volume(int(cfg.get("volume", 100)))
                times = max(1, min(10, int(cfg.get("play_count", 1))))
                for _ in range(times):
                    # 只有真正开始放音时才通知界面，避免「合成还要 2 秒、弹窗已经跳了」
                    self._say_once(text, cfg, notify=not notified)
                    notified = True
                    if self.on_idle is None:
                        pass
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._busy = False
                self._q.task_done()
                print("[语音] %s 念完：%s" % (time.strftime("%H:%M:%S"), text), flush=True)
                # 队列真的空了才通知「念完了」，中间还有下一条就先别关弹窗
                if self._q.empty() and self.on_idle:
                    try:
                        self.on_idle()
                    except Exception:  # noqa: BLE001
                        pass

    def _notify_start(self, text: str) -> None:
        print("[语音] %s 开始念：%s" % (time.strftime("%H:%M:%S"), text), flush=True)
        if self.on_start:
            try:
                self.on_start(text)
            except Exception:  # noqa: BLE001
                pass

    def _prompt_sound(self, cfg: dict) -> None:
        kind = cfg.get("prompt_sound", "beep")
        if kind == "none":
            return
        if kind == "custom":
            p = cfg.get("sound_file") or ""
            if p:
                path = p if os.path.isabs(p) else str(SOUND_DIR / p)
                if play_file(path):
                    return
        beep()

    def _say_once(self, text: str, cfg: dict, notify: bool = True) -> None:
        engine = cfg.get("tts_engine", "auto")
        voice = cfg.get("tts_voice") or "zh-CN-XiaoxiaoNeural"
        rate = int(cfg.get("tts_rate", 0))
        if engine in ("auto", "edge"):
            mp3 = _edge_tts(text, voice, rate)      # 合成（可能要 1~3 秒）
            if mp3:
                if notify:
                    self._notify_start(text)        # 播放前一刻通知界面，弹窗和声音同时开始
                if play_file(mp3):
                    return
            if engine == "edge":
                if notify:
                    self._notify_start(text)
                _sapi_speak(text)
                return
        if notify:
            self._notify_start(text)
        _sapi_speak(text)

    # ----------------------------------------------------------------- API
    def say(self, text: str, prompt: bool = False) -> None:
        text = (text or "").strip()
        if not text:
            return
        self._ensure()
        cfg = CONFIG.as_dict()
        try:
            self._q.put_nowait((text, cfg, prompt))
        except queue.Full:
            pass

    @property
    def busy(self) -> bool:
        return self._busy or not self._q.empty()


SPEAKER = Speaker()


def compose_phrase(template: str, number: str, name: str, teacher: str, note: str) -> str:
    """把模板里的占位符换成真实内容。"""
    tpl = template or "请%number%号%name%到%teacher%办公室%note%"
    note_txt = ("，" + note) if note else ""
    text = (
        tpl.replace("%number%", str(number or ""))
        .replace("%name%", str(name or ""))
        .replace("%teacher%", str(teacher or "老师"))
        .replace("%note%", note_txt)
    )
    return " ".join(text.split())
