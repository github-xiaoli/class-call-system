"""设备身份：机器识别码 + 主机名。

为什么需要它
- 手机在校外没法记 IP，也没法记 6 位房间号后面还带一堆参数；
  于是让每台教室电脑用「机器识别码」向信令服务器申领一个固定的**主机名**（如 cc-a1b2c3），
  手机只要输「主机名 + PIN」就能找到这台电脑。
- 识别码由本机的多个硬件/系统标识拼出来（机器 GUID、网卡、计算机名、系统盘序列号），
  换电脑一定变、同一台电脑重装前基本不变；它只用来申领主机名，不上传任何其他信息。
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid

UA = "ClassCaller/3.0 (Windows)"

HOSTNAME_RE = r"^[a-z0-9]([a-z0-9-]{2,22})[a-z0-9]$"


# ------------------------------------------------------------------ 机器识别码
def _machine_guid() -> str:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            return str(winreg.QueryValueEx(key, "MachineGuid")[0])
    except Exception:  # noqa: BLE001
        return ""


def _volume_serial() -> str:
    try:
        import ctypes

        root = os.environ.get("SystemDrive", "C:") + "\\"
        serial = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            root, None, 0, ctypes.byref(serial), None, None, None, 0
        )
        return "%08X" % serial.value if ok else ""
    except Exception:  # noqa: BLE001
        return ""


def machine_code() -> str:
    """12 位大写设备识别码。"""
    parts = [
        _machine_guid(),
        "%012X" % uuid.getnode(),
        socket.gethostname().upper(),
        os.environ.get("COMPUTERNAME", "").upper(),
        os.environ.get("PROCESSOR_IDENTIFIER", ""),
        _volume_serial(),
    ]
    raw = "|".join(parts).encode("utf-8", "ignore")
    return hashlib.sha256(raw).hexdigest()[:12].upper()


def short_code(code: str | None = None) -> str:
    """取识别码前 6 位小写，做默认主机名的后缀。"""
    c = (code or machine_code()).lower()
    return c[:6]


def default_hostname(code: str | None = None) -> str:
    return "cc-" + short_code(code)


def valid_hostname(name: str) -> bool:
    import re

    return bool(re.match(HOSTNAME_RE, (name or "").strip().lower()))


def normalize_hostname(name: str) -> str:
    """把用户输入整理成合法主机名：小写、空格转 -、去非法字符。"""
    s = (name or "").strip().lower()
    s = s.replace(" ", "-").replace("_", "-")
    s = "".join(ch for ch in s if ch.isalnum() or ch == "-")
    s = "-".join(part for part in s.split("-") if part)
    return s[:24]


# --------------------------------------------------------------- 信令侧调用
class SignalAPI:
    """信令服务器上的设备名册接口（Cloudflare Worker）。"""

    def __init__(self, base: str):
        base = (base or "").strip().rstrip("/")
        if base.startswith("wss://"):
            base = "https://" + base[6:]
        elif base.startswith("ws://"):
            base = "http://" + base[5:]
        elif not base:
            base = "https://signal.xhzx.qzz.io"
        self.base = base

    def _call(self, path: str, body: dict | None = None, timeout: float = 20.0,
              token: str | None = None):
        """调云端接口。

        国内网络到 Cloudflare 的 TLS 握手偶发卡住（表现为 handshake timed out），
        所以这里失败会自动重试 2 次，并把 connect 超时压短，免得一次卡 30 秒。
        """
        url = self.base + path
        data = None
        headers = {"User-Agent": UA}
        if token:
            headers["X-CC-Admin"] = token
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        last = (0, {"ok": False, "error": "未知错误"})
        for attempt in range(3):
            req = urllib.request.Request(url, data=data, headers=headers,
                                         method="POST" if body is not None else "GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                try:
                    return e.code, json.loads(e.read().decode("utf-8"))
                except Exception:  # noqa: BLE001
                    return e.code, {"ok": False, "error": "HTTP %s" % e.code}
            except Exception as e:  # noqa: BLE001
                last = (0, {"ok": False, "error": str(e)})
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        return last

    def claim(self, code: str, hostname: str, name: str) -> tuple[bool, str]:
        st, body = self._call(
            "/api/device/claim", {"code": code, "hostname": hostname, "name": name}
        )
        if st == 200 and body.get("ok"):
            return True, ""
        if body.get("error") == "hostname_taken":
            return False, "这个主机名已经被别的电脑占用了"
        return False, str(body.get("error") or "申领主机名失败")

    def release(self, code: str, hostname: str) -> bool:
        st, body = self._call("/api/device/release", {"code": code, "hostname": hostname})
        return st == 200 and bool(body.get("ok"))

    def exists(self, hostname: str) -> dict:
        st, body = self._call("/api/device/get?hostname=" + urllib.parse.quote(hostname))
        return body if st == 200 else {"ok": False, "exists": False}

    # ---------------------------------------------------------- 管理密码 / 设备表（云端）
    def admin_login(self, password: str) -> tuple[int, dict]:
        """密码由 Cloudflare Worker 校验，本机只中转（不在本机存密码）。"""
        return self._call("/api/admin/login", {"password": password})

    def admin_set(self, token: str, password: str) -> tuple[int, dict]:
        return self._call("/api/admin/set", {"token": token, "password": password})

    def devices(self, token: str) -> tuple[int, dict]:
        return self._call("/api/device/devices", None, token=token)

    def device_add(self, token: str, code: str, hostname: str, name: str) -> tuple[int, dict]:
        return self._call("/api/device/devices/add",
                          {"code": code, "hostname": hostname, "name": name}, token=token)

    def device_rename(self, token: str, code: str, name: str) -> tuple[int, dict]:
        return self._call("/api/device/devices/rename", {"code": code, "name": name}, token=token)

    def device_delete(self, token: str, code: str) -> tuple[int, dict]:
        return self._call("/api/device/devices/delete", {"code": code}, token=token)

    def online(self, hostname: str) -> bool:
        st, body = self._call("/api/online?hostname=" + urllib.parse.quote(hostname))
        return bool(st == 200 and body.get("online"))

