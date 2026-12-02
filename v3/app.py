# -*- coding: utf-8 -*-
"""兼容入口（给旧版启动器和旧版升级器用）。

旧版（2.x）的启动器和升级器都认 `app.py`：
- 升级器会检查更新包里「必须有 app.py」，否则判定不是有效更新包；
- 启动器/快捷方式一般是 `python app.py`。
所以 v3 保留这个文件，把请求原样转交给 `run.py`，行为完全一致。
"""
from __future__ import annotations

import os
import runpy
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 有些旧脚本会 `from app import app` 拿 Flask 实例，这里也备一份
try:
    from web.app import create_app as _create_app

    app = _create_app()
except Exception:  # noqa: BLE001
    app = None


if __name__ == "__main__":
    runpy.run_path(os.path.join(HERE, "run.py"), run_name="__main__")
