"""一次性小工具：给所有模板补上 config.js / p2p.js 两个脚本引用。"""
from pathlib import Path

TPL = Path(__file__).resolve().parent.parent / "templates"
OLD = '<script src="/static/cc.js"></script>'
NEW = (
    '<script src="/static/config.js"></script>\n'
    '<script src="/static/p2p.js"></script>\n'
    '<script src="/static/cc.js"></script>'
)

changed = []
for p in TPL.glob("*.html"):
    s = p.read_text("utf-8")
    if OLD in s and "/static/config.js" not in s:
        p.write_text(s.replace(OLD, NEW), "utf-8")
        changed.append(p.name)
print("updated:", ", ".join(changed) or "none")
