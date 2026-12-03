"""打 Windows 安装包（v3 版）：NSIS 只做壳，程序文件用 7-Zip 追加到 exe 末尾。

用法（在 v3 目录下）：
    python build\\make_installer.py                # 正式包：装到 Program Files，需要管理员
    python build\\make_installer.py --test         # 测试包：装到 LOCALAPPDATA，不提权
    python build\\make_installer.py --reuse        # 复用 payload（1~4 步跳过），只重编壳
    python build\\make_installer.py --no-python    # 不带 Python 运行时（机器上已有 Python 时用）

前置条件：
    * NSIS 3（makensis.exe 在 PATH 里，或设 NSIS_HOME）
    * 7-Zip 的 7zr.exe 放在 build\\tools\\7zr.exe（或 PATH 里）

产物：
    dist-installer\\班级叫号器_安装包_v<版本>.exe

设计要点（和 2.x 一致，踩过的坑也照旧避开）：
  1. NSIS 32 位对单个几百 MB 的嵌入文件容易内存映射失败 → 大文件不做 File 嵌入；
  2. payload 用 7zr 单独压好，二进制追加到 exe 末尾；安装时 `7zr x "$EXEPATH"` 就地解自己；
  3. 壳只有几百 KB，改界面重打十几秒。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

V3 = Path(__file__).resolve().parent.parent          # …\jiaoban\v3
BUILD = V3 / "build"
PAYLOAD = BUILD / "payload"
DIST = V3 / "dist-installer"
SEVENZR = BUILD / "tools" / "7zr.exe"

SKIP_DIRS = {"__pycache__", "dist", "dist-installer", "dist-release", "build", "data",
             ".git", ".venv", "node_modules", "tools"}
SKIP_EXT = {".pyc", ".pyo", ".log", ".part", ".tmp", ".bak", ".migrated"}
# 这些包跟班级叫号器无关，装进去只是让安装包变大
SKIP_PACKAGES = {
    "playwright", "pymupdf", "fitz", "matplotlib", "torch", "pandas", "scipy",
    "ipython", "jupyter", "jupyter_client", "jupyter_core", "notebook", "sphinx",
    "pytest", "_pytest", "pip", "setuptools", "wheel", "tornado", "zmq",
    "debugpy", "IPython", "nbconvert", "nbformat", "pygments",
}


def log(step: str, msg: str) -> None:
    print("[%s] %s" % (step, msg), flush=True)


def read_version() -> str:
    sys.path.insert(0, str(V3))
    from core.updater import APP_VERSION       # noqa: PLC0415

    return APP_VERSION


# ---------------------------------------------------------------- 1 代码
def stage_code(version: str) -> Path:
    target = PAYLOAD / version
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    count = 0
    for dirpath, dirnames, filenames in os.walk(V3):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel = os.path.relpath(dirpath, V3)
        if rel == ".":
            rel = ""
        if rel.split(os.sep)[0] in SKIP_DIRS:
            continue
        for fn in filenames:
            if Path(fn).suffix.lower() in SKIP_EXT:
                continue
            src = Path(dirpath) / fn
            dst = target / rel / fn
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            count += 1
    log("1/6", "代码已暂存：%d 个文件 → payload\\%s" % (count, version))
    return target


def stage_data(template: Path) -> None:
    """把运行需要但不该打包用户数据的东西放好：图标、启动器、说明。"""
    (PAYLOAD / "data").mkdir(parents=True, exist_ok=True)
    # NSIS/PIL 都要「真 ICO」。项目里只有 PNG，这里现场转一份多尺寸的 .ico
    src_png = V3 / "static" / "icon.png"
    dst_ico = PAYLOAD / "data" / "icon.ico"
    made = False
    if src_png.exists():
        try:
            from PIL import Image

            img = Image.open(src_png).convert("RGBA")
            img.save(dst_ico, format="ICO",
                     sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
            made = True
        except Exception as exc:  # noqa: BLE001
            print("[3/6] 图标转换失败：", exc)
    if not made:
        alt = V3 / "static" / "icon.ico"
        if alt.exists():
            shutil.copy2(alt, dst_ico)

    # 根目录的版本路由器：快捷方式调用的是它，升级后自动切到新版本目录
    launcher = V3 / "deploy" / "start.py"
    if launcher.exists():
        shutil.copy2(launcher, PAYLOAD / "start.py")

    # 启动器：pythonw.exe run.py（run.py 自己会做迁移、看门狗、界面）
    (PAYLOAD / "启动-隐藏窗口.vbs").write_text(
        'CreateObject("WScript.Shell").Run "pythonw.exe run.py", 0, False\r\n', "gbk"
    )
    (PAYLOAD / "start.bat").write_text(
        "@echo off\r\ntitle 班级叫号器\r\n\"%~dp0python\\python.exe\" run.py\r\npause\r\n", "gbk"
    )
    (PAYLOAD / "version.json").write_text(
        json.dumps({"version": read_version(), "edition": "full"}, ensure_ascii=False, indent=2), "utf-8"
    )


# ---------------------------------------------------------------- 2 Python
def _stage_site_packages() -> None:
    """当前环境（venv）里装的第三方包要一起带走，否则装到别的机器上 import flask 就炸。"""
    import site

    dst = PAYLOAD / "python" / "Lib" / "site-packages"
    dst.mkdir(parents=True, exist_ok=True)
    seen_dirs = set()
    # 优先用项目自己的 venv：真正的运行依赖（flask/aiortc/cv2…）装在这里，
    # 而不是打包脚本所用的那个解释器里。
    preferred = [
        str(V3.parent.parent / ".venv-p2p" / "Lib" / "site-packages"),
        str(V3 / ".venv" / "Lib" / "site-packages"),
    ]
    for entry in preferred + site.getsitepackages() + [site.getusersitepackages()] + list(sys.path):
        if not entry or "site-packages" not in entry.lower():
            continue
        p = Path(entry)
        if not p.is_dir() or str(p) in seen_dirs:
            continue
        seen_dirs.add(str(p))
        for item in p.iterdir():
            if item.name in ("__pycache__",) or item.name.startswith("~"):
                continue
            target = dst / item.name
            try:
                if target.exists():
                    continue
                if item.name.lower() in SKIP_PACKAGES:
                    continue
                if item.name == "__pycache__":
                    continue
                if item.is_dir():
                    shutil.copytree(item, target, ignore=shutil.ignore_patterns(
                        "__pycache__", "*.pyc", "tests", "test"))
                else:
                    shutil.copy2(item, target)
            except Exception:  # noqa: BLE001
                pass
    log("2/6", "第三方依赖已并入 python\\Lib\\site-packages")


def stage_python() -> None:
    dst = PAYLOAD / "python"
    if dst.exists():
        log("2/6", "Python 运行时已存在，跳过")
        _stage_site_packages()
        return
    # 用当前解释器所在的安装目录（venv 的话找它的 base）
    exe = Path(sys.executable)
    candidates = [exe.parent]
    base = getattr(sys, "_base_executable", "")
    if base:
        candidates.append(Path(base).parent)
    for cand in candidates:
        if (cand / "python.exe").exists() and (cand / "Lib").exists():
            shutil.copytree(cand, dst, ignore=shutil.ignore_patterns(
                "__pycache__", "*.pyc", "Lib\\test", "Lib\\test*", "Doc", "Scripts\\*.py"))
            _stage_site_packages()
            log("2/6", "Python 运行时已复制：%s → payload\\python" % cand)
            return
    raise SystemExit("找不到可用的 Python 安装目录，请用官方安装版 Python 运行本脚本")


# ---------------------------------------------------------------- 3 杂项
def stage_misc(version: str) -> Path:
    """放图标、启动器，并生成 NSIS 的 build_defs.nsh。

    踩坑记录：NSIS 的 File / !define 对「非 ASCII 绝对路径」不友好（会静默报
    Error in script on line N 且不给原因），所以进入安装器的东西一律先复制到
    build\ 目录，再用相对路径引用；产物也先写成 ASCII 名，追加完 payload 再改名。
    """
    stage_data(V3)

    # File 要用的东西复制到 build，走相对路径
    if SEVENZR.exists():
        shutil.copy2(SEVENZR, BUILD / "7zr.exe")
    icon_src = PAYLOAD / "data" / "icon.ico"
    if icon_src.exists():
        shutil.copy2(icon_src, BUILD / "icon.ico")

    (BUILD / "out").mkdir(parents=True, exist_ok=True)
    defs = BUILD / "build_defs.nsh"
    body = (
        '!define APP_VERSION "%s"\n'
        '!define APP_NAME "班级叫号器"\n'
        '!define APP_PUBLISHER "ClassCaller"\n'
        '!define SEVENZR "7zr.exe"\n'
        '!define PAYLOAD "payload\\payload.7z"\n'
        '!define ICON "icon.ico"\n'
        '!define OUTFILE "out\\classcaller-setup-%s.exe"\n'
    ) % (version, version)
    io.open(defs, "w", encoding="utf-8-sig", newline="\r\n").write(body)
    log("3/6", "已生成 build_defs.nsh（版本 %s）" % version)
    return BUILD / "cqt.nsi"


# ---------------------------------------------------------------- 4 压缩
def pack_payload(version: str) -> Path:
    if not SEVENZR.exists():
        found = shutil.which("7zr") or shutil.which("7za") or shutil.which("7z")
        if not found:
            raise SystemExit("缺少 7zr.exe：请放到 build\\tools\\7zr.exe，或装 7-Zip 并加进 PATH")
        sz = Path(found)
    else:
        sz = SEVENZR
    out = PAYLOAD / "payload.7z"
    if out.exists():
        out.unlink()
    cmd = [str(sz), "a", "-t7z", "-m0=lzma2", "-mx=5", "-ms=off", "-mmt=on", str(out),
           version, "python", "data", "start.py", "start.bat",
           "启动-隐藏窗口.vbs", "version.json"]
    log("4/6", "压缩 payload（这一步最慢）…")
    subprocess.run(cmd, cwd=str(PAYLOAD), check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    log("4/6", "payload.7z 完成：%.1f MB" % (out.stat().st_size / 1048576))
    return out


# ---------------------------------------------------------------- 5 NSIS
def compile_shell(test_mode: bool) -> Path:
    makensis = shutil.which("makensis") or shutil.which("makensis.exe")
    if not makensis:
        cands = [
            os.environ.get("NSIS_HOME", ""),
            r"C:\Program Files (x86)\NSIS",
            r"C:\Program Files\NSIS",
            r"C:\Users\李语晨\Desktop\班级叫号器\build\tools\nsis\Bin",
            str(BUILD / "tools" / "nsis" / "Bin"),
        ]
        for home in cands:
            if not home:
                continue
            for name in ("makensis.exe", "makensis"):
                cand = Path(home) / name
                if cand.exists():
                    makensis = str(cand)
                    break
            if makensis:
                break
    if not makensis:
        raise SystemExit("找不到 makensis.exe：设 NSIS_HOME 指向 NSIS\\Bin，或放到 build\\tools\\nsis\\Bin")
    DIST.mkdir(parents=True, exist_ok=True)
    args = [makensis, "/V2"]
    args.append("/DTESTMODE" if test_mode else "/DPRODMODE")
    args.append(str(BUILD / "cqt.nsi"))
    log("5/6", "编译 NSIS 壳…")
    subprocess.run(args, check=True, cwd=str(BUILD))
    exe = BUILD / "out" / ("classcaller-setup-%s%s.exe"
                           % (read_version(), "-test" if test_mode else ""))
    if not exe.exists():
        raise SystemExit("NSIS 没有产出 exe，检查 build_defs.nsh 的 OUTFILE")
    return exe


# ---------------------------------------------------------------- 6 追加
def append_payload(exe: Path, version: str, test_mode: bool = False) -> Path:
    data = (PAYLOAD / "payload.7z").read_bytes()
    with exe.open("ab") as fh:
        fh.write(data)
    DIST.mkdir(parents=True, exist_ok=True)
    final = DIST / ("班级叫号器_安装包_v%s%s.exe" % (version, "_测试版" if test_mode else ""))
    shutil.move(str(exe), str(final))
    log("6/6", "安装包完成：%s（%.1f MB）" % (final.name, final.stat().st_size / 1048576))
    return final


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="测试包（装到 LOCALAPPDATA，不提权）")
    ap.add_argument("--reuse", action="store_true", help="复用 payload，只重编壳")
    ap.add_argument("--no-python", action="store_true", help="不打包 Python 运行时")
    args = ap.parse_args()

    version = read_version()
    print("=" * 60)
    print("  班级叫号器 安装包  v%s  %s" % (version, "（测试版）" if args.test else "（正式版）"))
    print("=" * 60)

    if not args.reuse:
        PAYLOAD.mkdir(parents=True, exist_ok=True)
        stage_code(version)
        if args.no_python:
            log("2/6", "按参数跳过 Python 运行时")
        else:
            stage_python()
        stage_misc(version)
        pack_payload(version)
    else:
        log("—", "--reuse：跳过 1~4 步，直接用现有 payload.7z")
        if not (PAYLOAD / "payload.7z").exists():
            raise SystemExit("还没有 payload.7z，先完整跑一次")

    exe = compile_shell(args.test)
    append_payload(exe, version, args.test)
    print("=" * 60)
    print("  完成：%s" % exe)
    print("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
