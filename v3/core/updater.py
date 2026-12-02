"""多通道升级（stable / beta / dev）。

思路
- 版本清单放在我们自己的静态站上（默认 `https://classcaller.pages.dev/update/channels.json`），
  里面按通道各写一条最新版本；本机只比自己这条通道以及它「下面」的通道：
      stable 只看 stable；beta 看 beta+stable；dev 看 dev+beta+stable
- 用户在网页或托盘里选通道，检查 → 提示 → 一键升级；
- 升级包是 zip：下载 → 校验 sha256 → 预检路径安全 → 覆盖程序目录（data/ 不动）→ 退出让看门狗重启；
- 覆盖前把被替换的文件备份到 data/updates/backup-<版本>-<时间>/，出问题能回滚。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from .config import APP_DIR, CONFIG, DATA_DIR

APP_VERSION = "3.1.0"
CHANNEL_RANK = {"stable": 1, "beta": 2, "dev": 3}
CHANNELS = ("stable", "beta", "dev")
# 通道清单放在仓库里（静态文件，避免 GitHub API 限流：未认证只有 60 次/小时）
REPO = "github-xiaoli/class-call-system"
# v3 的代码与清单都在「测试」分支（main 保持原样）；分支名是中文，放在 URL 里要转义
REPO_BRANCH = "测试"
BRANCH_ENC = "%E6%B5%8B%E8%AF%95"
MIRRORS = [
    "https://raw.githubusercontent.com/" + REPO + "/" + BRANCH_ENC + "/channels.json",
    "https://cdn.jsdelivr.net/gh/" + REPO + "@" + BRANCH_ENC + "/channels.json",
    "https://gh-proxy.com/https://raw.githubusercontent.com/" + REPO + "/" + BRANCH_ENC + "/channels.json",
    "https://ghfast.top/https://raw.githubusercontent.com/" + REPO + "/" + BRANCH_ENC + "/channels.json",
]
DEFAULT_MANIFEST = MIRRORS[0]
UPDATE_DIR = DATA_DIR / "updates"
UA = "ClassCaller-Updater/%s (Windows)" % APP_VERSION


def _ver_tuple(v: str) -> tuple:
    parts = []
    for piece in str(v or "0").replace("-", ".").split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts)


def newer(a: str, b: str) -> bool:
    return _ver_tuple(a) > _ver_tuple(b)


def channel_of_config() -> str:
    ch = str(CONFIG.get("update_channel") or "stable").lower()
    return ch if ch in CHANNEL_RANK else "stable"


def visible_channels(channel: str) -> set[str]:
    """该通道能看到哪些通道的版本（向下兼容）。"""
    rank = CHANNEL_RANK.get(channel, 1)
    return {c for c, r in CHANNEL_RANK.items() if r <= rank}


class Updater:
    def __init__(self):
        self._lock = threading.RLock()
        self._state = {
            "phase": "idle",        # idle | checking | found | downloading | installing | done | error | uptodate
            "percent": 0,
            "detail": "",
            "error": "",
            "latest": None,         # 通道里最新那条
            "current": APP_VERSION,
            "channel": channel_of_config(),
            "checked_at": "",
        }
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 状态
    def state(self) -> dict:
        with self._lock:
            st = dict(self._state)
            st["channel"] = channel_of_config()
            st["channels"] = list(CHANNELS)
            return st

    def _set(self, **kw) -> None:
        with self._lock:
            self._state.update(kw)

    # ------------------------------------------------------------------ 清单
    def manifest_url(self) -> str:
        return str(CONFIG.get("update_url") or DEFAULT_MANIFEST)

    def _fetch(self, url: str, timeout: float = 20.0) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def manifest_urls(self) -> list[str]:
        """用户指定的地址优先；否则依次尝试 4 个镜像（原项目同款做法）。"""
        custom = str(CONFIG.get("update_url") or "").strip()
        if custom:
            return [custom]
        return list(MIRRORS)

    def fetch_manifest(self) -> dict:
        """取清单；支持两种格式：{"channels": {...}} 或 {"stable": {...}, ...}。"""
        last_err = None
        for url in self.manifest_urls():
            try:
                data = self._fetch(url, timeout=12)
            except Exception as e:  # noqa: BLE001
                last_err = e
                continue
            if isinstance(data, dict) and isinstance(data.get("channels"), dict):
                return data["channels"]
            if isinstance(data, dict):
                return data
        raise RuntimeError(str(last_err or "清单不可用"))

    def check(self) -> dict:
        self._set(phase="checking", percent=0, detail="正在检查更新…", error="")
        channel = channel_of_config()
        try:
            chans = self.fetch_manifest()
        except Exception as e:  # noqa: BLE001
            self._set(phase="error", error="检查失败：%s" % e, detail="")
            return self.state()

        best = None
        for ch in visible_channels(channel):
            entry = chans.get(ch)
            if not isinstance(entry, dict):
                continue
            entry = dict(entry)
            entry.setdefault("channel", ch)
            if not entry.get("version"):
                continue
            if best is None or newer(entry["version"], best.get("version", "0")):
                best = entry

        now = time.strftime("%Y-%m-%d %H:%M:%S")
        if best and newer(best.get("version", "0"), APP_VERSION):
            self._set(phase="found", latest=best, checked_at=now, detail="发现新版本 %s" % best["version"])
        else:
            self._set(phase="uptodate", latest=best, checked_at=now, detail="已经是最新版本")
        return self.state()

    # ------------------------------------------------------------------ 升级
    def start(self) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.state()
            if self._state.get("phase") not in ("found", "error", "uptodate"):
                self.check()
            latest = self._state.get("latest")
            if not latest or not newer(latest.get("version", "0"), APP_VERSION):
                self._set(phase="uptodate", detail="没有可用的新版本")
                return self.state()
            self._set(phase="downloading", percent=0, detail="正在下载…", error="")
            self._thread = threading.Thread(target=self._run, args=(dict(latest),), daemon=True,
                                            name="updater")
            self._thread.start()
        return self.state()

    # ---------------------------------------------------------------- 内部
    def _run(self, meta: dict) -> None:
        version = str(meta.get("version"))
        try:
            UPDATE_DIR.mkdir(parents=True, exist_ok=True)
            zip_path = UPDATE_DIR / ("cc-%s.zip" % version)
            self._download(str(meta.get("url") or ""), zip_path, meta.get("sha256"))
            self._set(phase="installing", percent=100, detail="正在安装…")
            staging = UPDATE_DIR / ("stage-%s" % version)
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            self._extract(zip_path, staging)
            backup = self._apply(staging, version)
            self._set(phase="done", percent=100,
                      detail="已升级到 %s，正在重启…（备份：%s）" % (version, backup.name))
            time.sleep(1.2)
            os._exit(3)  # 交给 run.py 的看门狗重启
        except Exception as e:  # noqa: BLE001
            self._set(phase="error", error="升级失败：%s" % e, detail="")

    def _download(self, url: str, dest: Path, sha256: str | None) -> None:
        if not url:
            raise ValueError("清单里没有下载地址")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("content-length") or 0)
            got = 0
            digest = hashlib.sha256()
            tmp = dest.with_suffix(".part")
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    digest.update(chunk)
                    got += len(chunk)
                    if total:
                        self._set(percent=min(99, int(got * 100 / total)),
                                  detail="正在下载… %d%%" % int(got * 100 / total))
            if sha256 and digest.hexdigest().lower() != str(sha256).lower():
                tmp.unlink(missing_ok=True)
                raise ValueError("安装包校验失败（sha256 不一致）")
            os.replace(tmp, dest)

    @staticmethod
    def _extract(zip_path: Path, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise ValueError("安装包里有不安全的路径：%s" % name)
                if info.is_dir():
                    continue
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)

    def _apply(self, staging: Path, version: str) -> Path:
        """把新文件覆盖到程序目录，返回备份目录。data/ 一律不动。"""
        backup = UPDATE_DIR / ("backup-%s-%s" % (version, time.strftime("%Y%m%d-%H%M%S")))
        backup.mkdir(parents=True, exist_ok=True)
        for src in staging.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(staging)
            parts = rel.parts
            if parts and parts[0] in ("data", "dist", "__pycache__"):
                continue
            dst = APP_DIR / rel
            if dst.exists():
                bak = backup / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(dst, bak)
                except OSError:
                    pass
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        (UPDATE_DIR / "last.json").write_text(
            json.dumps({"version": version, "backup": str(backup),
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False),
            "utf-8",
        )
        return backup

    def rollback(self) -> dict:
        """把最近一次升级备份覆盖回去。"""
        info_path = UPDATE_DIR / "last.json"
        if not info_path.exists():
            raise ValueError("没有可回滚的升级记录")
        info = json.loads(info_path.read_text("utf-8"))
        backup = Path(info.get("backup") or "")
        if not backup.exists():
            raise ValueError("备份目录已经不在了")
        for src in backup.rglob("*"):
            if src.is_file():
                rel = src.relative_to(backup)
                dst = APP_DIR / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        info_path.unlink(missing_ok=True)
        return {"rolled_back_to": info.get("version", "")}


UPDATER = Updater()
