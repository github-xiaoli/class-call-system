"""设备管理页的「管理密码」。

为什么单独设一个密码（而不是用 PIN）
- PIN 是给学生/同事连这台电脑用的，整天在手机上敲；
- 设备管理能改主机名、删设备、释放云端登记，属于「改配置」，必须更高一级；
- 而且这道校验**一定在服务端做**：页面本身是静态的，光靠前端隐藏等于没有。

实现：密码只存 PBKDF2 哈希；登录成功后发一个 HMAC 签名的令牌，
之后每个 device.* 命令都要带上这个令牌，服务端逐个校验（HTTP 和 P2P 都一样）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from .config import DATA_DIR

AUTH_PATH = DATA_DIR / "auth.json"
ADMIN_LEN = 8          # 8 位小写字母 + 数字
_ITER = 120_000
TOKEN_TTL = 2 * 3600          # 管理令牌 2 小时过期


def _hash(pw: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, _ITER).hex()


class Admin:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else AUTH_PATH
        self._lock = threading.RLock()
        self._data: dict = {}
        self._load()
        self.ensure()

    # ------------------------------------------------------------------ IO
    def _load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    self._data = json.loads(self.path.read_text("utf-8"))
                except (OSError, ValueError):
                    self._data = {}
            if not isinstance(self._data, dict):
                self._data = {}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)

    # --------------------------------------------------------------- 密码
    def ensure(self) -> str:
        """首次运行时生成一个 8 位管理密码，返回明文（用于本机展示）。"""
        with self._lock:
            if self._data.get("admin_hash"):
                return self._data.get("admin_plain", "")
            pw = self._random()
            self._set(pw)
            return pw

    @staticmethod
    def _random() -> str:
        """8 位：小写字母 + 数字（按你的要求）。"""
        alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
        return "".join(secrets.choice(alphabet) for _ in range(ADMIN_LEN))

    def _set(self, pw: str) -> None:
        salt = secrets.token_bytes(16)
        self._data["admin_salt"] = salt.hex()
        self._data["admin_hash"] = _hash(pw, salt)
        self._data["admin_plain"] = pw
        self._data["admin_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save()

    def plain(self) -> str:
        with self._lock:
            return self._data.get("admin_plain", "")

    @property
    def updated(self) -> str:
        return self._data.get("admin_updated", "")

    def set_password(self, pw: str) -> str:
        pw = str(pw or "").strip()
        if len(pw) < 6:
            raise ValueError("管理密码至少 6 位")
        with self._lock:
            self._set(pw)
            return pw

    def rotate(self) -> str:
        with self._lock:
            pw = self._random()
            self._set(pw)
            return pw

    def verify(self, pw: str) -> bool:
        with self._lock:
            salt = bytes.fromhex(self._data.get("admin_salt", "") or "00")
            target = self._data.get("admin_hash", "")
            if not target:
                return False
            return hmac.compare_digest(_hash(str(pw or ""), salt), target)

    # --------------------------------------------------------------- 令牌
    def _sign(self, exp: int) -> str:
        key = bytes.fromhex(self._data.get("secret") or "")
        if not key:                      # pin 模块会写 secret；没有就用固定盐兜底
            key = hashlib.sha256(b"cc-admin-fallback").digest()
        return hmac.new(key, ("admin:%d" % exp).encode(), hashlib.sha256).hexdigest()[:32]

    def issue(self, ttl: int = TOKEN_TTL) -> str:
        exp = int(time.time()) + int(ttl)
        return "%d.%s" % (exp, self._sign(exp))

    def check(self, token: str | None) -> bool:
        if not token or "." not in str(token):
            return False
        exp_s, sig = str(token).split(".", 1)
        try:
            exp = int(exp_s)
        except ValueError:
            return False
        if exp < time.time():
            return False
        return hmac.compare_digest(sig, self._sign(exp))

    def status(self) -> dict:
        return {"updated": self.updated, "enabled": bool(self._data.get("admin_hash"))}


ADMIN = Admin()
