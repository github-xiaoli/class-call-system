"""Web 外壳：页面 + 认证 + 一个统一的 /api/rpc 通道 + 二进制传输。

认证规则（和原来的账号体系相比简单得多）：
- 教室电脑本机（127.0.0.1）直接放行，老师不需要输 PIN；
- 其他设备（同一局域网里的手机/平板）要先输 PIN，拿到 Cookie 令牌；
- 改 PIN、重启这类命令只允许本机调用。
"""
from __future__ import annotations

import io
import os
import threading
import time
from pathlib import Path

from flask import (
    Flask,
    make_response,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
)

from core import netif
from core.api import ApiError, dispatch
from core.config import CONFIG, DATA_DIR, STATIC_DIR, TEMPLATE_DIR
from core.desk import SCREEN
from core.fs import FS
from core.pin import PIN
from core.store import STORE

APP_VERSION = "3.1.0"
ASSET_V = "3.1.0b3"
COOKIE = "cc_token"


def _client_ip() -> str:
    addr = request.remote_addr or ""
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        addr = fwd.split(",")[0].strip() or addr
    return addr


def _ctx() -> dict:
    addr = _client_ip()
    return {"local": netif.is_loopback(addr), "ip": addr}


def _logged_in() -> bool:
    return PIN.check(request.cookies.get(COOKIE))


def create_app() -> Flask:
    app = Flask(__name__, template_folder=str(TEMPLATE_DIR), static_folder=str(STATIC_DIR))
    app.config.update(SECRET_KEY=os.urandom(16).hex(), JSON_AS_ASCII=False, MAX_CONTENT_LENGTH=None)
    app.config["TEMPLATES_AUTO_RELOAD"] = True   # 改模板不用重启，方便现场调样式
    app.jinja_env.auto_reload = True
    app.jinja_env.globals["version"] = APP_VERSION
    app.jinja_env.globals["asset_v"] = ASSET_V

    PUBLIC = ("/login", "/api/auth/login", "/api/auth/session", "/api/health", "/favicon.ico")

    # ------------------------------------------------------------------ 门禁
    ALLOW_WHEN_BLOCKED = ("/static/style.css", "/static/icon.png", "/static/icon.svg",
                          "/favicon.ico")

    @app.before_request
    def _gate():
        path = request.path
        ctx = _ctx()
        # 「关闭一切外部访问」优先：除本机外，连 health / 静态资源都挡（只放行图标和样式，好让提示页能看）
        if PIN.blocked() and not ctx["local"] and path not in ALLOW_WHEN_BLOCKED:
            if path.startswith("/api/"):
                return jsonify(
                    ok=False, error="外部访问已关闭，请到教室电脑本机重新开启",
                    code="external_blocked", blocked=True,
                ), 403
            return render_template("blocked.html"), 403
        if path.startswith("/static/") or path in PUBLIC:
            return None
        if ctx["local"]:
            return None
        if not CONFIG.get("pin_required_lan"):
            return None
        if _logged_in():
            return None
        if path.startswith("/api/"):
            return jsonify(ok=False, error="需要 PIN 码登录", code="need_login", need_login=True), 401
        nxt = request.full_path if request.query_string else path
        return redirect("/login?next=" + nxt)

    # ------------------------------------------------------------------ 页面
    def page(name: str, **kw):
        return render_template(name, **kw)

    @app.route("/")
    def home():
        return page("app.html", initial="index")

    # 所有页面都返回同一个外壳，只是把「先显示哪一页」注入进去；切页由前端路由完成
    @app.route("/roster")
    def page_roster():
        return page("app.html", initial="roster")

    @app.route("/files")
    def page_files():
        return page("app.html", initial="files")

    @app.route("/monitor")
    def page_monitor():
        return page("app.html", initial="monitor")

    @app.route("/remote")
    def page_remote():
        return page("app.html", initial="remote")

    @app.route("/logs")
    def page_logs():
        return page("app.html", initial="logs")

    @app.route("/devices")
    def page_devices():
        return page("app.html", initial="devices")

    @app.route("/settings/<key>")
    def settings_page(key: str):
        if key not in ("personal", "network", "control", "update"):
            return redirect("/settings/personal")
        return page("app.html", initial="settings")

    @app.route("/api/identity.txt")
    def identity_txt():
        """本机导出「设备标识」文本文件（只允许本机）。"""
        if not _ctx()["local"]:
            return jsonify(ok=False, error="只能在本机导出"), 403
        from core.device import machine_code
        from core.pin import PIN
        from urllib.parse import quote

        cfg = CONFIG.as_dict()
        code = str(cfg.get("device_code") or "") or machine_code()
        hostname = str(cfg.get("hostname") or "")
        name = str(cfg.get("device_name") or "")
        lines = [
            "班级叫号器 · 设备标识",
            "=" * 28,
            "设备识别码：%s" % code,
            "主机名：%s" % hostname,
            "设备名：%s" % name,
            "PIN 码：%s" % PIN.plain(),
            "",
            "本机打开：http://127.0.0.1:%s/" % (cfg.get("port") or 8848),
            "校外连接：https://classcaller.pages.dev",
            "",
            "导出时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
            "",
            "提示：主机名 + PIN 是给手机用的；设备识别码用于在「设备管理」里登记这台电脑。",
        ]
        text = "\r\n".join(lines) + "\r\n"
        resp = make_response(text)
        resp.headers["Content-Type"] = "text/plain; charset=utf-8"
        resp.headers["Content-Disposition"] = (
            "attachment; filename=\"classcaller-%s.txt\"; filename*=UTF-8''%s"
            % (code, quote("设备标识-%s.txt" % code))
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # 页面片段：切页时前端只换这一块，P2P 连接不断
    PARTIALS = {"index", "roster", "files", "monitor", "remote", "logs", "devices", "settings"}

    @app.route("/partials/<name>")
    def partial(name: str):
        name = name[:-5] if name.endswith(".html") else name   # 允许带/不带 .html
        if name not in PARTIALS:
            return jsonify(ok=False, error="no such partial"), 404
        ctx = {"active": ""}
        resp = make_response(page("partials/%s.html" % name, **ctx))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ------------------------------------------------------------------ 认证
    @app.route("/api/health")
    def health():
        return jsonify(ok=True, version=APP_VERSION)

    @app.route("/api/auth/session")
    def auth_session():
        ctx = _ctx()
        return jsonify(
            ok=True,
            local=ctx["local"],
            logged_in=ctx["local"] or _logged_in(),
            pin_required=bool(CONFIG.get("pin_required_lan")),
            next=request.args.get("next", "/"),
        )

    @app.route("/api/auth/login", methods=["POST"])
    def auth_login():
        data = request.get_json(silent=True) or {}
        pin = "".join(ch for ch in str(data.get("pin", "")) if ch.isdigit())
        ok, msg = PIN.verify(pin)
        if not ok:
            STORE.log("pin.fail", "%s %s" % (_client_ip(), msg))
            st = PIN.status()
            return jsonify(ok=False, error=msg, locked=st["locked"], fails_left=st["fails_left"],
                           blocked=st["blocked"]), 401 if not st["blocked"] else 403
        token = PIN.issue()
        resp = jsonify(ok=True, token=token)
        # 会话级 Cookie：不设 max_age，浏览器关掉页面即失效（「一直连到关闭网页」）
        resp.set_cookie(COOKIE, token, httponly=True, samesite="Lax", path="/")
        STORE.log("pin.ok", _client_ip())
        return resp

    @app.route("/api/auth/logout", methods=["POST"])
    def auth_logout():
        resp = jsonify(ok=True)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ------------------------------------------------------------------- RPC
    @app.route("/api/rpc", methods=["POST"])
    def rpc():
        body = request.get_json(silent=True) or {}
        cmd = str(body.get("cmd") or "")
        payload = body.get("payload") or {}
        try:
            data = dispatch(cmd, payload, _ctx())
            return jsonify(ok=True, data=data)
        except ApiError as e:
            out = {"ok": False, "error": e.message, "code": e.code}
            out.update(e.extra)
            return jsonify(out), e.status

    # ------------------------------------------------------------- 二进制通道
    @app.route("/api/screen/shot")
    def screen_shot():
        quality = request.args.get("quality") or CONFIG.get("monitor_quality") or "standard"
        try:
            jpeg, w, h = SCREEN.jpeg(str(quality))
        except Exception as e:  # noqa: BLE001
            return jsonify(ok=False, error="抓屏失败：%s" % e), 500
        resp = Response(jpeg, mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Screen-Width"] = str(w)
        resp.headers["X-Screen-Height"] = str(h)
        return resp

    @app.route("/api/fs/download")
    def fs_download():
        path = request.args.get("path", "")
        try:
            st = FS.stat(path)
            if st["is_dir"]:
                return jsonify(ok=False, error="这是一个文件夹"), 400
        except ApiError as e:
            return jsonify(ok=False, error=e.message), e.status
        except Exception as e:  # noqa: BLE001
            return jsonify(ok=False, error=str(e)), 400

        def _gen():
            for chunk in FS.read_chunks(path):
                yield chunk

        resp = Response(_gen(), mimetype="application/octet-stream")
        # 前端可以指定下载名（打包下载时 zip 落在临时目录，名字带时间戳前缀，不适合给用户看）
        name = request.args.get("name") or os.path.basename(path)
        from urllib.parse import quote

        resp.headers["Content-Disposition"] = "attachment; filename*=UTF-8''%s" % quote(name)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/fs/upload", methods=["POST"])
    def fs_upload():
        path = request.form.get("path", "")
        files = request.files.getlist("file") or []
        if not files:
            return jsonify(ok=False, error="没有收到文件"), 400
        results = []
        for f in files:
            name = f.filename or "unnamed"
            try:
                res = FS.save_stream(path, name, lambda: f.stream.read(256 * 1024))
                results.append(res)
            except Exception as e:  # noqa: BLE001
                return jsonify(ok=False, error="%s 保存失败：%s" % (name, e)), 400
        STORE.log("fs.upload", "%s -> %s" % (len(results), path))
        return jsonify(ok=True, data={"uploaded": results})

    @app.route("/api/sound/upload", methods=["POST"])
    def sound_upload():
        ctx = _ctx()
        if not ctx["local"]:
            return jsonify(ok=False, error="提示音只能在教室电脑本机上传"), 403
        f = request.files.get("file")
        if not f or not (f.filename or "").lower().endswith(".wav"):
            return jsonify(ok=False, error="请选择 .wav 文件"), 400
        from core.api import SOUND_DIR

        SOUND_DIR.mkdir(parents=True, exist_ok=True)
        target = SOUND_DIR / "prompt.wav"
        f.save(str(target))
        data = dispatch("sound.upload", {"path": str(target)}, ctx)
        return jsonify(ok=True, data=data)

    # ------------------------------------------------------------------ misc
    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(str(STATIC_DIR), "favicon.ico")

    @app.errorhandler(404)
    def _404(e):
        if request.path.startswith("/api/"):
            return jsonify(ok=False, error="接口不存在", code="not_found"), 404
        return redirect("/")

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    return app


def start_p2p_if_enabled() -> None:
    if not CONFIG.get("p2p_enabled"):
        return
    try:
        from core.rtc import HOST

        HOST.start()
    except Exception as e:  # noqa: BLE001
        STORE.log("p2p.error", str(e))
