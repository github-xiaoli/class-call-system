"""配置读写：data/config.json。

设计要点
- 只有 DEFAULTS 里声明过的键才会被接受，避免前端乱塞键把文件写脏；
- 写入走「临时文件 + 替换」，断电也不会留下半个 JSON；
- 读的时候缺键自动补默认值，升级版本不会因为少了新键而崩。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = APP_DIR / "data"
STATIC_DIR = APP_DIR / "static"
TEMPLATE_DIR = APP_DIR / "templates"


DEFAULTS: dict = {
    # ---------- 叫号 ----------
    "phrase": "请%number%号%name%到%teacher%办公室%note%",
    "play_count": 1,
    "duplicate_minutes": 5,
    "prompt_enabled": True,
    "prompt_sound": "beep",          # beep | none | custom
    "sound_file": "",                # data/sounds/xxx.wav
    "volume_enabled": False,
    "volume": 100,
    "tts_engine": "auto",            # auto | edge | comtypes
    "tts_voice": "zh-CN-XiaoxiaoNeural",
    "tts_rate": 0,
    "teacher": "",
    # ---------- 内网服务 ----------
    "host": "0.0.0.0",
    "port": 8848,
    "autostart": False,              # 开机自启（本机计划任务）
    "pin_required_lan": True,        # 局域网访问需要 PIN
    # ---------- 监控与远控 ----------
    "monitor_quality": "standard",   # smooth | standard | hd
    "gesture": "zoom_scroll",        # zoom_scroll | touch
    "remote_touch": "auto",          # auto | touch | mouse
    # ---------- P2P 直连 ----------
    "hostname": "",                  # 向信令服务器申领的主机名，如 cc-a1b2c3
    "device_name": "",               # 设备显示名，如「三年二班教室电脑」
    "device_code": "",               # 本机识别码（缓存，方便展示）
    "device_registered": False,      # 云端名册里是否有这台机器（False 时本机要弹窗警告）
    "signal_url": "wss://signal.xhzx.qzz.io",
    "remote_url": "https://classcaller.pages.dev",   # 校外访问页地址（静态页，只做直连）
    "p2p_enabled": False,
    # ---------- 多通道升级 ----------
    "update_channel": "stable",   # stable | beta | dev
    "update_url": "",             # 留空=用 GitHub 仓库的 channels.json（多镜像自动重试）
    "update_auto": True,          # 启动后自动查一次
    # ---------- 班级监控 ----------
    "camera_index": 0,
    "camera_quality": "standard",
    "camera_fps": 15,
    "mic_enabled": True,
    "talk_enabled": True,
}

# 只接受这些键
_ALLOWED = set(DEFAULTS)
_MAXLEN = {
    "phrase": 400,
    "teacher": 20,
    "host": 64,
    "tts_voice": 64,
    "hostname": 24,
    "device_name": 40,
    "device_code": 24,
    "signal_url": 200,
    "remote_url": 200,
    "update_url": 260,
    "update_channel": 12,
}


def _coerce(key: str, value):
    """把前端传来的值收敛到默认值的类型上。"""
    default = DEFAULTS[key]
    try:
        if isinstance(default, bool):
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
        if isinstance(default, int):
            iv = int(value)
            lo, hi = 0, 100
            if key == "port":
                lo, hi = 1, 65535
            elif key == "play_count":
                lo, hi = 1, 10
            elif key == "volume":
                lo, hi = 0, 100
            elif key == "duplicate_minutes":
                lo, hi = 0, 1440
            elif key == "tts_rate":
                lo, hi = -50, 50
            elif key == "camera_fps":
                lo, hi = 1, 30
            elif key == "camera_index":
                lo, hi = 0, 9
            return max(lo, min(hi, iv))
        if isinstance(default, str):
            s = str(value)
            return s[: _MAXLEN.get(key, 200)]
    except (TypeError, ValueError):
        return copy.deepcopy(default)
    return value


class Config:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else (DATA_DIR / "config.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data = copy.deepcopy(DEFAULTS)
        self.load()

    # ------------------------------------------------------------------ IO
    def load(self) -> dict:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text("utf-8"))
                except (OSError, ValueError):
                    raw = {}
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if k in _ALLOWED:
                            self._data[k] = _coerce(k, v)

            return self.as_dict()

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8"
            )
            os.replace(tmp, self.path)

    # --------------------------------------------------------------- access
    def get(self, key: str, default=None):
        with self._lock:
            return self._data.get(key, DEFAULTS.get(key, default))

    def as_dict(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, patch: dict) -> dict:
        """只写入已知键，返回最新配置。"""
        with self._lock:
            for k, v in (patch or {}).items():
                if k in _ALLOWED:
                    self._data[k] = _coerce(k, v)
            self.save()
            return self.as_dict()


CONFIG = Config()
