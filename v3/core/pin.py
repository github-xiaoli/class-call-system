"""PIN 码认证：替代原来的「账号 + 密码 + 管理员」体系。

安全模型（v3 定稿）
- PIN 是 6 位随机数字，只存 PBKDF2 哈希；明文只留在本机 data/auth.json，用于在教室电脑屏幕上显示。
- 输错 5 次 → 锁 5 分钟；
- 解锁后再输错 5 次 → **关闭一切外部访问**（局域网 + P2P 全部拒绝），
  必须在教室电脑本机点「重新开启外部访问」才恢复；
- 只要有一次认证成功，就清空错误次数与计数。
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
PIN_LEN = 6
_ITER = 120_000
TOKEN_TTL = 12 * 3600        # 令牌只在这次浏览里用（浏览器关闭即失效，cookie 是会话级）
LOCK_SECONDS = 5 * 60        # 5 次错误 → 禁 5 分钟
MAX_FAILS = 5                # 每 5 次算一轮
MAX_STRIKES = 2              # 两轮 = 关闭一切外部访问


def _hash(pin: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, _ITER).hex()


class Pin:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else AUTH_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data: dict = {}
        self._fails = 0          # 本轮已错次数
        self._strikes = 0        # 已经错了几轮
        self._lock_until = 0.0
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
            if not self._data.get("secret"):
                self._data["secret"] = secrets.token_hex(32)

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------------ PIN
    def ensure(self) -> str:
        """还没设过 PIN 就生成一个，返回明文。"""
        with self._lock:
            if self._data.get("pin_hash"):
                return self._data.get("plain", "")
            pin = "".join(secrets.choice("0123456789") for _ in range(PIN_LEN))
            self._set_locked(pin)
            return pin

    def _set_locked(self, pin: str) -> None:
        salt = secrets.token_bytes(16)
        self._data["salt"] = salt.hex()
        self._data["pin_hash"] = _hash(pin, salt)
        self._data["plain"] = pin
        self._data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save()
        self._fails = 0
        self._strikes = 0
        self._lock_until = 0.0

    def set_pin(self, pin: str) -> str:
        pin = "".join(ch for ch in str(pin) if ch.isdigit())
        if len(pin) != PIN_LEN:
            raise ValueError("PIN 必须是 %d 位数字" % PIN_LEN)
        if len(set(pin)) == 1:
            raise ValueError("PIN 不能是同一个数字重复")
        with self._lock:
            self._set_locked(pin)
            return pin

    def regenerate(self) -> str:
        with self._lock:
            pin = "".join(secrets.choice("0123456789") for _ in range(PIN_LEN))
            self._set_locked(pin)
            return pin

    def plain(self) -> str:
        with self._lock:
            return self._data.get("plain", "")

    @property
    def updated(self) -> str:
        return self._data.get("updated", "")

    # --------------------------------------------------------------- 锁定状态
    def locked_for(self) -> int:
        return max(0, int(self._lock_until - time.time()))

    def blocked(self) -> bool:
        """是否已关闭一切外部访问（只能在本机重新开启）。"""
        with self._lock:
            return bool(self._data.get("external_blocked"))

    def unblock(self, rotate: bool = True) -> dict:
        """本机手动重新开启外部访问；默认顺便换一个新 PIN（防止旧 PIN 已泄露）。"""
        with self._lock:
            self._data["external_blocked"] = False
            self._data.pop("blocked_at", None)
            self._save()
            self._fails = 0
            self._strikes = 0
            self._lock_until = 0.0
            new_pin = ""
            if rotate:
                new_pin = "".join(secrets.choice("0123456789") for _ in range(PIN_LEN))
                self._set_locked(new_pin)
            st = self.status()
            st["new_pin"] = new_pin
            return st

    def status(self) -> dict:
        with self._lock:
            return {
                "locked": self.locked_for(),
                "fails": self._fails,
                "fails_left": max(0, MAX_FAILS - self._fails),
                "strikes": self._strikes,
                "blocked": bool(self._data.get("external_blocked")),
                "blocked_at": self._data.get("blocked_at", ""),
                "max_fails": MAX_FAILS,
            }

    # ----------------------------------------------------------------- 校验
    def verify(self, pin: str) -> tuple[bool, str]:
        with self._lock:
            if self._data.get("external_blocked"):
                return False, "外部访问已关闭，请在教室电脑本机上重新开启"
            left = self.locked_for()
            if left:
                return False, "输错次数太多，请 %d 分 %02d 秒后再试" % (left // 60, left % 60)

            salt = bytes.fromhex(self._data.get("salt", ""))
            ok = hmac.compare_digest(_hash(str(pin), salt), self._data.get("pin_hash", ""))
            if ok:
                # 认证成功：清空错误次数（这是唯一会被清零的路径）
                self._fails = 0
                self._strikes = 0
                return True, ""

            self._fails += 1
            if self._fails < MAX_FAILS:
                return False, "PIN 码不对，还可以试 %d 次" % (MAX_FAILS - self._fails)

            # 满 5 次为一轮
            self._fails = 0
            self._strikes += 1
            if self._strikes >= MAX_STRIKES:
                self._data["external_blocked"] = True
                self._data["blocked_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self._save()
                return False, "错误次数过多，已关闭一切外部访问，请到教室电脑本机重新开启"
            self._lock_until = time.time() + LOCK_SECONDS
            return False, "输错 %d 次，已锁定 5 分钟" % MAX_FAILS

    # --------------------------------------------------------------- token
    def _sign(self, exp: int) -> str:
        key = bytes.fromhex(self._data["secret"])
        return hmac.new(key, str(exp).encode(), hashlib.sha256).hexdigest()[:32]

    def issue(self, ttl: int = TOKEN_TTL) -> str:
        exp = int(time.time()) + int(ttl)
        return "%d.%s" % (exp, self._sign(exp))

    def check(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        exp_s, sig = token.split(".", 1)
        try:
            exp = int(exp_s)
        except ValueError:
            return False
        if exp < time.time():
            return False
        return hmac.compare_digest(sig, self._sign(exp))


PIN = Pin()
