r"""开机自启：往「启动」文件夹里放一个快捷方式。

不写注册表、不装服务，删掉快捷方式就取消了——教室电脑上老师自己能弄明白。
用 pythonw.exe 启动，开机时不会弹黑窗口。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .config import APP_DIR

LNK_NAME = "班级叫号器.lnk"


def _startup_dir() -> Path:
    import os

    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"


def _lnk_path() -> Path:
    return _startup_dir() / LNK_NAME


def is_enabled() -> bool:
    return _lnk_path().exists()


def _pythonw() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def enable() -> dict:
    startup = _startup_dir()
    startup.mkdir(parents=True, exist_ok=True)
    lnk = _lnk_path()
    script = (
        "$ws = New-Object -ComObject WScript.Shell;"
        "$s = $ws.CreateShortcut('%s');"
        "$s.TargetPath = '%s';"
        "$s.Arguments = 'run.py';"
        "$s.WorkingDirectory = '%s';"
        "$s.WindowStyle = 7;"
        "$s.Description = '班级叫号器';"
        "$s.Save()"
    ) % (str(lnk), _pythonw(), str(APP_DIR))
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {"enabled": lnk.exists(), "path": str(lnk)}


def disable() -> dict:
    lnk = _lnk_path()
    try:
        lnk.unlink(missing_ok=True)
    except OSError:
        pass
    return {"enabled": lnk.exists(), "path": str(lnk)}
