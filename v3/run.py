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


def _child() -> int:
    """真正跑 Web 服务的子进程。"""
    from core import netif
    from core.config import CONFIG
    from core.pin import PIN
    from web.app import create_app, start_p2p_if_enabled

    # 旧版（2.x）数据一次性迁移过来：名条 / 叫号记录 / 提示音
    try:
        from core.migrate import migrate_if_needed

        report = migrate_if_needed()
        if report.get("roster") or report.get("calls"):
            print("[迁移] 已从旧版本导入 名条 %d 条、记录 %d 条"
                  % (report.get("roster", 0), report.get("calls", 0)))
    except Exception as exc:  # noqa: BLE001
        print("[迁移] 旧数据导入失败（不影响使用）：", exc)

    # 启动即用「设备标识码」认领主机名：先离线写进配置，再后台向信令服务器申领
    try:
        from core.api import ensure_identity
        from core.device import default_hostname, machine_code, normalize_hostname

        code = str(CONFIG.get("device_code") or "") or machine_code()
        hostname = normalize_hostname(str(CONFIG.get("hostname") or "")) or default_hostname(code)
        CONFIG.update({"device_code": code, "hostname": hostname})
        print("[身份] 设备标识码 %s → 主机名 %s" % (code, hostname))

        def _claim_identity():
            for attempt in range(3):
                try:
                    info = ensure_identity(force=True)
                    if info.get("claimed"):
                        print("[身份] 已在云端登记：%s（%s）" % (info["hostname"], info["name"]))
                        return
                    print("[身份] 云端登记失败：%s" % (info.get("error") or "未知原因"))
                except Exception as exc:  # noqa: BLE001
                    print("[身份] 云端登记异常：%s" % exc)
                time.sleep(5)
            # 三次都失败：本机弹窗警告
            from core import desktop_ui

            desktop_ui.notify_error(
                "这台电脑还没有在服务器上登记（校外将连不上）。",
                "1) 检查这台电脑能不能上网（要访问 signal.xhzx.qzz.io）；\n"
                "2) 打开「设备管理」点「重新申领本机主机名」；\n"
                "3) 申领成功后手机用「主机名 + PIN」连接。",
            )

        threading.Thread(target=_claim_identity, name="claim-identity", daemon=True).start()
    except Exception as exc:  # noqa: BLE001
        print("[身份] 初始化失败（不影响局域网使用）：", exc)

    cfg = CONFIG.as_dict()
    port = int(cfg.get("port") or 8848)
    host = cfg.get("host") or "0.0.0.0"
    app = create_app()
    start_p2p_if_enabled()

    # ---------------- 原生界面（启动动画 / 弹窗 / 面板 / 托盘） ----------------
    from core.desktop_ui import HAS_WIN32, init_desktop
    from core.store import STORE

    desktop = None
    if HAS_WIN32:
        try:
            desktop = init_desktop(
                str(ROOT / "data"),
                port,
                get_records=lambda: STORE.call_list(80),
                get_status=lambda: "主机名 %s · PIN %s · %d 个设备在线"
                % (CONFIG.get("hostname") or "—", PIN.plain(), 0),
            )
            desktop.show_splash()
            desktop.splash_status("正在读取配置…")
        except Exception as exc:  # noqa: BLE001
            print("[界面] 原生界面初始化失败，改为纯网页模式：", exc)
            desktop = None

    def say(text):
        print("[启动] " + text)
        if desktop:
            desktop.splash_status(text)

    say("正在启动服务…")
    ips = netif.lan_ips()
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
        app.run(host=host, port=port, threaded=True, use_reloader=False, debug=False)
        return 0

    # 服务跑在后台线程，主线程留给 Windows 消息循环（原生界面必须这样）
    from werkzeug.serving import make_server

    say("正在打开网页服务…")
    server = make_server(host, port, app, threaded=True)
    http_thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    http_thread.start()
    say("就绪")
    time.sleep(0.4)
    desktop.close_splash()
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


def _supervise() -> int:
    code = 0
    while True:
        child = subprocess.call([sys.executable, str(ROOT / "run.py"), "--child"])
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
