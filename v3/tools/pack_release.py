"""打包发布包：生成能被「旧版升级器」直接安装的 zip，并输出 channels.json 片段。

为什么是这种结构
    旧版 update.py 的 `_install_zip()` 会：解压到临时目录 → 找一个顶层目录 →
    校验该目录里有 `app.py` → 整个目录搬到 `ROOT_DIR/<版本号>/`。
所以我们的包必须是：
    3.1.0/
        app.py            ← 兼容入口（旧启动器认它）
        run.py  core/  web/  templates/  static/  requirements.txt ...
        （不含 data/、dist/、__pycache__、*.log）

用法：
    python tools/pack_release.py            # 生成 dist-release/3.1.0.zip
    python tools/pack_release.py --upload   # 再顺手发 GitHub Release 并更新 channels.json
"""
from __future__ import annotations

import json
import os
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.updater import APP_VERSION, _ver_tuple  # noqa: E402

OUT_DIR = ROOT / "dist-release"
SKIP_DIRS = {"data", "dist", "dist-release", "tools", "__pycache__", ".git", ".venv"}
SKIP_EXT = {".pyc", ".log", ".part", ".tmp", ".bak", ".migrated"}
INCLUDE_TOOLS = False


def build_zip(version: str = APP_VERSION) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    name = "%s.zip" % version
    target = OUT_DIR / name
    if target.exists():
        target.unlink()
    count = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(ROOT.rglob("*")):
            rel = path.relative_to(ROOT)
            if not path.is_file():
                continue
            if any(part in SKIP_DIRS for part in rel.parts):
                continue
            if not INCLUDE_TOOLS and rel.parts and rel.parts[0] == "tools":
                continue
            if path.suffix.lower() in SKIP_EXT:
                continue
            if rel.name.startswith("icon-") or rel.name.endswith((".ico", ".png")) and rel.parts[0] != "static":
                continue
            arc = "%s/%s" % (version, rel.as_posix())
            zf.write(path, arc)
            count += 1
    print("打包完成：%s（%d 个文件，%.1f KB）" % (target.name, count, target.stat().st_size / 1024))
    return target


def sha256_of(path: Path) -> str:
    h = sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest_entry(version: str, url: str, channel: str = "stable", notes: str = "") -> dict:
    zip_path = OUT_DIR / ("%s.zip" % version)
    size = zip_path.stat().st_size if zip_path.exists() else 0
    return {
        "version": version,
        "channel": channel,
        "url": url,
        "size": size,
        "sha256": sha256_of(zip_path) if zip_path.exists() else "",
        "notes": notes or ("班级叫号器 %s" % version),
        "published": __import__("time").strftime("%Y-%m-%d"),
    }


def main() -> int:
    version = APP_VERSION
    for arg in sys.argv[1:]:
        if arg.startswith("--version="):
            version = arg.split("=", 1)[1]
    zip_path = build_zip(version)
    entry = manifest_entry(version, "")
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    print("\n下一步：把 %s 上传到 GitHub Release（tag v%s），"
          "再更新仓库里的 channels.json（%s）" % (zip_path.name, version, _ver_tuple(version)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
