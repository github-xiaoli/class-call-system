r"""开机自启：往「启动」文件夹里放一个快捷方式。

不写注册表、不装服务，删掉快捷方式就取消了——教室电脑上老师自己能弄明白。
用 pythonw.exe 启动，开机时不会弹黑窗口。

（历史坑：以前用 PowerShell 的 WScript.Shell 建快捷方式，中文路径/中文名字
 经过 -Command 传参会被编码搞坏，直接以退出码 1 失败。改成优先用 pywin32 的
 COM 接口，退一步用批处理文件，两条路都不依赖命令行编码。）
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import APP_DIR

LNK_NAME = "班级叫号器.lnk"
CMD_NAME = "班级叫号器-开机启动.cmd"


def _startup_dir() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"


def _lnk_path() -> Path:
    return _startup_dir() / LNK_NAME


def _cmd_path() -> Path:
    return _startup_dir() / CMD_NAME


def _pythonw() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def _entry() -> tuple[str, str, str]:
    """返回 (目标程序, 参数, 工作目录)。装成安装包后是 pythonw.exe + run.py。"""
    return _pythonw(), "run.py", str(APP_DIR)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ClassCaller"


def _reg_set() -> bool:
    """兜底方案：写 HKCU 的 Run 键（启动文件夹写不进去时用）。"""
    try:
        import winreg

        target, args, workdir = _entry()
        cmd = '"%s" %s' % (target, args)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)
        return True
    except Exception:  # noqa: BLE001
        return False


def _reg_del() -> None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, RUN_NAME)
    except Exception:  # noqa: BLE001
        pass


def _reg_get() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_NAME)
            return str(v)
    except Exception:  # noqa: BLE001
        return ""


def is_enabled() -> bool:
    return _lnk_path().exists() or _cmd_path().exists() or bool(_reg_get())


def _make_lnk() -> Path:
    """用 pywin32 的 COM 建快捷方式（对中文路径安全）。"""
    import win32com.client  # 只有 Windows 才有

    target, args, workdir = _entry()
    shell = win32com.client.Dispatch("WScript.Shell")
    lnk = shell.CreateShortcut(str(_lnk_path()))
    lnk.TargetPath = target
    lnk.Arguments = args
    lnk.WorkingDirectory = workdir
    lnk.WindowStyle = 7          # 最小化，开机时别占屏
    lnk.Description = "班级叫号器"
    try:
        icon = Path(APP_DIR) / "data" / "icon.ico"
        if icon.exists():
            lnk.IconLocation = str(icon)
    except Exception:  # noqa: BLE001
        pass
    lnk.Save()
    return _lnk_path()


def _make_cmd() -> Path:
    """退路：往启动文件夹丢一个 cmd（系统按 OEM 代码页读，写 GBK）。"""
    target, args, workdir = _entry()
    body = (
        "@echo off\r\n"
        'cd /d "%s"\r\n'
        'start "" "%s" %s\r\n' % (workdir, target, args)
    )
    _cmd_path().write_bytes(body.encode("gbk", "replace"))
    return _cmd_path()


def enable() -> dict:
    startup = _startup_dir()
    startup.mkdir(parents=True, exist_ok=True)
    err = ""
    for maker in (_make_lnk, _make_cmd):
        try:
            path = maker()
            if path.exists():
                return {"enabled": True, "path": str(path), "kind": path.suffix.lstrip(".")}
        except Exception as exc:  # noqa: BLE001
            err = "%s: %s" % (type(exc).__name__, exc)
    if _reg_set():                      # 启动文件夹被策略挡住时，用注册表 Run 键
        return {"enabled": True, "path": RUN_KEY + "\\" + RUN_NAME, "kind": "registry"}
    return {"enabled": is_enabled(), "path": str(_lnk_path()), "error": err}


def disable() -> dict:
    _reg_del()
    for p in (_lnk_path(), _cmd_path()):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    return {"enabled": is_enabled(), "path": str(_lnk_path())}
