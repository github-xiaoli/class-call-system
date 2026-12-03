"""版本路由启动器（装在安装目录根，由快捷方式调用）。

安装目录结构：
    <安装目录>\
        start.py          ← 本文件：挑一个版本目录并启动它
        python\pythonw.exe
        3.1.0\run.py      ← 真正干活的代码（OTA 升级会新增 3.1.1\ 这样的目录）
        data\             ← 名单、记录、日志（升级不动）

为什么要有它：OTA 升级是「装一个新版本目录」，快捷方式不变的写死某个版本号
就会升级后启动不了老版本还在跑的情况。这里每次启动挑版本号最大的那个。
"""
from __future__ import annotations

import os
import re
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def version_key(name: str):
    parts = re.findall(r"\d+", name)
    return tuple(int(p) for p in parts) if parts else (0,)


def find_version_dir() -> Path | None:
    cands = []
    for child in HERE.iterdir():
        if not child.is_dir() or child.name == "python":
            continue
        if (child / "run.py").exists():
            cands.append(child)
    if not cands:
        return None
    cands.sort(key=lambda p: version_key(p.name), reverse=True)
    return cands[0]


def main() -> int:
    ver = find_version_dir()
    if ver is None:
        print("安装目录里找不到程序文件（没有 <版本>\\run.py），请重新安装。")
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0, "安装目录不完整，找不到程序文件。\n请重新运行安装包。",
                "班级叫号器", 0x10)
        except Exception:  # noqa: BLE001
            pass
        return 1

    os.chdir(ver)
    sys.path.insert(0, str(ver))
    sys.argv = [str(ver / "run.py")] + sys.argv[1:]
    runpy.run_path(str(ver / "run.py"), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
