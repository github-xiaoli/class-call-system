"""启动入口：python run.py

- 有网无网都能跑：默认 0.0.0.0:8848，本机浏览器打开 http://127.0.0.1:8848/
- 用「父进程看门狗 + 子进程服务」的结构，页面上的「重启软件」才能真正重启
- 首次启动会生成 6 位 PIN，打印在控制台，也可以在本机「内网服务」页里看
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _ensure_stdio() -> None:
    """用 pythonw.exe 启动时没有 stdout/stderr，print() 会直接抛异常把进程搞死。
    这里把输出接到 data\\logs\\console.log，既安全又方便排查。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        logdir = ROOT / "data" / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        fh = open(logdir / "console.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
    except Exception:  # noqa: BLE001
        class _Sink:
            def write(self, *_a, **_k):
                return 0

            def flush(self):
                pass

            def isatty(self):
                return False

        if sys.stdout is None:
            sys.stdout = _Sink()
        if sys.stderr is None:
            sys.stderr = _Sink()


_ensure_stdio()


def _child() -> int:
    """真正跑 Web 服务的子进程。启动过程会一步步显示进度。"""
    from core import netif
    from core.config import CONFIG
    from core.pin import PIN
    from core.store import STORE
    from core.desktop_ui import HAS_WIN32, init_desktop
    from web.app import create_app, start_p2p_if_enabled

    port = int(CONFIG.get("port") or 8848)
    host = str(CONFIG.get("host") or "0.0.0.0")

    # ---------------- 先把启动窗口立起来，后面每一步都往上写进度 ----------------
    desktop = None
    if HAS_WIN32:
        try:
            desktop = init_desktop(
                str(ROOT / "data"),
                port,
                get_records=lambda: STORE.call_list(80),
                get_status=lambda: "主机名 %s · PIN %s" % (CONFIG.get("hostname") or "—", PIN.plain()),
            )
            desktop.show_splash()
        except Exception as exc:  # noqa: BLE001
            print("[界面] 原生界面初始化失败，改为纯网页模式：", exc)
            desktop = None

    def _progress(pct: int, text: str) -> None:
        """只显示「当前正在做什么」：窗口里是单行；控制台原地刷新同一行。"""
        if desktop is not None:
            try:
                desktop.splash_status(text)
            except Exception:  # noqa: BLE001
                pass
        # 控制台也用同一行覆盖，不把上一步留在屏幕上
        pad = " " * max(0, 60 - len(text) * 2)
        try:
            sys.stdout.write("\r[启动] " + text + pad)
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            pass

    def _progress_done() -> None:
        try:
            sys.stdout.write("\r" + " " * 80 + "\r")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 1 配置
    _progress(6, "载入配置")
    _progress(12, "检查旧版本数据…")
    try:
        from core.migrate import migrate_if_needed

        report = migrate_if_needed()
        if report.get("roster") or report.get("calls"):
            print("[迁移] 已从旧版本导入 名条 %d 条、记录 %d 条"
                  % (report.get("roster", 0), report.get("calls", 0)))
    except Exception as exc:  # noqa: BLE001
        print("[迁移] 旧数据导入失败（不影响使用）：", exc)

    # ------------------------------------------------------- 2 设备标识码
    _progress(20, "生成设备标识码…")
    code = ""
    hostname = ""
    try:
        from core.device import default_hostname, machine_code, normalize_hostname

        code = str(CONFIG.get("device_code") or "") or machine_code()
        hostname = normalize_hostname(str(CONFIG.get("hostname") or "")) or default_hostname(code)
        CONFIG.update({"device_code": code, "hostname": hostname})
        _progress(28, "设备标识码 %s" % code)
    except Exception as exc:  # noqa: BLE001
        print("[身份] 设备标识码生成失败：", exc)

    # ------------------------------------------- 3 向信令服务器申领主机名
    _progress(34, "向信令服务器申领主机名…")

    def _claim_identity() -> None:
        from core.api import ensure_identity

        for attempt in range(3):
            try:
                _progress(34 + attempt * 6, "正在申领主机名（第 %d 次）…" % (attempt + 1))
                info = ensure_identity(force=True)
                if info.get("claimed"):
                    _progress(48, "主机名已登记：%s" % info.get("hostname"))
                    return
                print("[身份] 申领失败：%s" % (info.get("error") or "未知原因"))
            except Exception as exc:  # noqa: BLE001
                print("[身份] 申领异常：", exc)
            time.sleep(4)
        _progress(48, "主机名申领失败（局域网仍可用）")
        try:
            from core import desktop_ui

            desktop_ui.notify_error(
                "这台电脑还没有在服务器上登记（校外将连不上）。",
                "1) 检查能不能上网（要访问 signal.xhzx.qzz.io）；\n"
                "2) 打开「设备管理」点「重新申领本机主机名」。",
            )
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_claim_identity, name="claim-identity", daemon=True).start()

    # --------------------------------------------------- 4 本机管理面板
    _progress(55, "启动本机管理面板…")
    app = create_app()
    _progress(62, "本机管理面板已就绪：http://127.0.0.1:%d/" % port)

    ips = netif.lan_ips()
    _progress_done()   # 清掉「当前动作」那行，别和横幅叠一起
    print("=" * 58)
    print("  班级叫号器  v3")
    print("=" * 58)
    print("  本机打开：   http://127.0.0.1:%d/" % port)
    for ip in ips[:3]:
        print("  手机/平板：  http://%s:%d/    PIN：%s" % (ip, port, PIN.plain()))
    print("  主机名（外网）：%s" % (CONFIG.get("hostname") or "—"))
    print("  数据目录：   %s" % (ROOT / "data"))
    print("=" * 58)
    print("  关闭这个窗口即停止服务（Ctrl+C）")
    sys.stdout.flush()

    if desktop is None:
        _progress(100, "启动完成（纯网页模式）")
        _progress_done()
        app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False)
        return 0

    # ------------------------------------------------- 5 打开网页服务端口
    from werkzeug.serving import make_server

    _progress(68, "监听端口 %d…" % port)
    server = make_server(host, port, app, threaded=True)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    _progress(74, "本机管理面板已启动")

    # ------------------------------------------------- 6 连接信令服务器
    _progress(78, "连接信令服务器…")
    start_p2p_if_enabled()

    def _watch_signal() -> None:
        from core.rtc import HOST

        for _ in range(40):                       # 最多等 20 秒
            if getattr(HOST, "_ws", None) is not None:
                _progress(86, "信令服务器已连接（房间 %s）" % (CONFIG.get("hostname") or "—"))
                return
            time.sleep(0.5)
        _progress(86, "信令服务器暂时连不上（会一直自动重试）")

    threading.Thread(target=_watch_signal, name="watch-signal", daemon=True).start()

    # ------------------------------------------------------- 7 检查更新
    _progress(90, "检查更新…")

    def _check_update() -> None:
        try:
            from core.updater import UPDATER

            st = UPDATER.check()
            if st.get("phase") == "found":
                latest = st.get("latest") or {}
                _progress(96, "发现新版本 %s" % latest.get("version", ""))
            else:
                _progress(96, "已是最新版本 %s" % (st.get("current") or ""))
        except Exception as exc:  # noqa: BLE001
            _progress(96, "检查更新失败（不影响使用）：%s" % exc)

    threading.Thread(target=_check_update, name="check-update", daemon=True).start()

    # --------------------------------------------------------- 8 完成
    _progress(100, "启动完成")
    _progress_done()
    time.sleep(0.8)
    try:
        desktop.close_splash()
    except Exception:  # noqa: BLE001
        pass
    desktop.on_quit(lambda: os._exit(0))
    try:
        desktop.run()
    except Exception as exc:  # noqa: BLE001
        print("[界面] 原生界面退出（网页服务继续运行）：", exc)
        while True:
            time.sleep(1)
    finally:
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001
            pass
    return 0

def _pythonw() -> str:
    """优先用 pythonw.exe：带窗口的 python.exe 会在屏幕上留一个黑框。"""
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.exists() else exe)


def _supervise() -> int:
    code = 0
    while True:
        child = subprocess.call(
            [_pythonw(), str(ROOT / "run.py"), "--child"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if child == 3:  # 页面上点了「重启软件」
            print("\n[看门狗] 收到重启请求，2 秒后重新启动…")
            time.sleep(2)
            continue
        code = child
        break
    return code


def main() -> int:
    # 注意：PowerShell 的 Start-Process 可能把 "run.py --child" 合成一个参数，
    # 所以这里按子串判断，别用 == 比较。
    if any("--child" in str(a) for a in sys.argv[1:]):
        return _child()

    # 端口被占用时给个明白话，而不是一堆 traceback
    from core import netif
    from core.config import CONFIG

    port = int(CONFIG.get("port") or 8848)
    ok, _ = netif.port_free(port)
    if not ok:
        s = socket.socket()
        try:
            s.settimeout(1.0)
            s.connect(("127.0.0.1", port))
            print("端口 %d 已经在运行了，直接打开浏览器。" % port)
            webbrowser.open("http://127.0.0.1:%d/" % port)
            return 0
        except OSError:
            print("端口 %d 被别的程序占用了，请在 data/config.json 里改一个端口。" % port)
            return 1
        finally:
            s.close()

    threading.Thread(
        target=lambda: (time.sleep(1.6), webbrowser.open("http://127.0.0.1:%d/" % port)),
        daemon=True,
    ).start()
    return _supervise()


if __name__ == "__main__":
    sys.exit(main())

