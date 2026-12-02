"""把「同一套前端」构建成可以放到 Cloudflare Pages 的静态站点。

远端页和本机页只有一处区别：`static/config.js` 里 CC_REMOTE=true，
于是所有页面自动改走 WebRTC 数据通道（CC.api），UI 一行都不用改。

用法：python tools/build_remote.py
产物：dist/
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jinja2 import Environment, FileSystemLoader, select_autoescape  # noqa: E402

VERSION = "3.1.0"
ASSET_V = "3.1.0b3"
DIST = ROOT / "dist"
SIGNAL = "wss://signal.xhzx.qzz.io"

# 模板 -> 输出路径（远端站点的 URL 靠 _redirects 做无扩展名映射）
PAGES = {
    "app.html": "app.html",       # 兜底
}
PAGE_FILES = {
    "index": "index.html",
    "roster": "roster.html",
    "files": "files.html",
    "monitor": "monitor.html",
    "remote": "remote.html",
    "logs": "logs.html",
    "devices": "devices.html",
    "settings": "settings.html",
}
PARTIALS = ("index", "roster", "files", "monitor", "remote", "logs", "devices", "settings")

# 说明：Pages 的「干净 URL」会自动把 /roster.html 重定向到 /roster，
# 所以页面本身不需要规则；只有 /settings/<页> 这种没有同名文件的路径需要重写。
REDIRECTS = """\
/settings/personal /settings/   200
/settings/network  /settings/   200
/settings/control  /settings/   200
/settings/update   /settings/   200
/login             /index.html  200
"""

CONFIG_JS = """\
/* 由 tools/build_remote.py 生成：远端版本走 P2P 直连 */
window.CC_REMOTE = true;
window.CC_SIGNAL = "%s";
""" % SIGNAL


def main() -> int:
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)

    env = Environment(
        loader=FileSystemLoader(str(ROOT / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    env.globals["version"] = VERSION
    env.globals["asset_v"] = ASSET_V

    for tpl, out in PAGES.items():
        html = env.get_template(tpl).render()
        target = DIST / out
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, "utf-8")
        print("render", out)

    # 每个页面路径生成一份外壳（URL 保持 /roster、/devices 这种形式）
    for name, out in PAGE_FILES.items():
        html = env.get_template("app.html").render(initial=name)
        (DIST / out).write_text(html, "utf-8")
        print("render", out, "(initial=%s)" % name)

    (DIST / "partials").mkdir(parents=True, exist_ok=True)
    for name in PARTIALS:
        html = env.get_template("partials/%s.html" % name).render(active="")
        (DIST / "partials" / (name + ".html")).write_text(html, "utf-8")
        print("render partials/%s.html" % name)

    static_dst = DIST / "static"
    shutil.copytree(ROOT / "static", static_dst)
    (static_dst / "config.js").write_text(CONFIG_JS, "utf-8")
    (DIST / "_redirects").write_text(REDIRECTS, "utf-8")
    (DIST / "_headers").write_text(
        "/*\n  X-Content-Type-Options: nosniff\n  Referrer-Policy: no-referrer\n", "utf-8"
    )
    print("dist ready:", DIST)
    return 0


if __name__ == "__main__":
    sys.exit(main())
