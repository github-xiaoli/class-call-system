"""从旧版（2.x）数据迁移到 v3。

旧版把一个教室的数据放在 `data/` 下：
    config.json（仍然是 config.json，字段大半同名，已被 v3 自动读取）
    roster.json（名条）  calls.json（叫号记录）  state.json（计数器）  sounds/*.wav
    auth.json / 账号库（v3 一律不用，直接忽略）

v3 用 SQLite（data/app.db），所以这里在**第一次启动**时把旧 JSON 导入，
导入完把旧文件改名成 `*.migrated`，避免重复导入。
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .config import CONFIG, DATA_DIR
from .store import STORE


def _read_json(path: Path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None


def _looks_like_old_roster(data) -> bool:
    if isinstance(data, dict):
        return bool(data)
    return isinstance(data, list) and bool(data)


def _iter_roster(data):
    """兼容几种旧结构：[[号,名], ...] / [{"number","name"}, ...] / {"号": "名"}。"""
    if isinstance(data, dict):
        for number, name in data.items():
            if isinstance(name, dict):
                name = name.get("name") or ""
            yield str(number), str(name)
        return
    for item in data or []:
        if isinstance(item, dict):
            number = item.get("number") or item.get("num") or item.get("id") or ""
            name = item.get("name") or item.get("student") or ""
            if number and name:
                yield str(number), str(name)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            yield str(item[0]), str(item[1])


def _iter_calls(data):
    for item in data or []:
        if not isinstance(item, dict):
            continue
        number = item.get("number") or ""
        name = item.get("name") or ""
        if not number:
            continue
        yield {
            "number": str(number),
            "name": str(name),
            "note": str(item.get("note") or ""),
            "teacher": str(item.get("teacher") or ""),
            "phrase": str(item.get("phrase") or ""),
            "ts": str(item.get("ts") or item.get("time") or ""),
        }


def migrate_if_needed() -> dict:
    """幂等：没有旧文件、或者已经导入过，就直接返回。"""
    report = {"roster": 0, "calls": 0, "config": 0, "skipped": ""}
    data_dir = Path(DATA_DIR)

    roster_path = data_dir / "roster.json"
    calls_path = data_dir / "calls.json"
    old_config_path = data_dir / "config.json"

    # ---------------- 配置补字段（旧字段名 → 新字段名） ----------------
    old_cfg = _read_json(old_config_path)
    if isinstance(old_cfg, dict):
        patch = {}
        if old_cfg.get("custom_sound_file") and not CONFIG.get("sound_file"):
            cand = data_dir / "sounds" / os.path.basename(str(old_cfg["custom_sound_file"]))
            if cand.exists():
                patch["sound_file"] = str(cand)
                patch["prompt_sound"] = "custom"
        if old_cfg.get("remote_touch_mode") and not CONFIG.get("remote_touch"):
            patch["remote_touch"] = str(old_cfg["remote_touch_mode"])
        if old_cfg.get("remote_gesture_mode") and not CONFIG.get("gesture"):
            patch["gesture"] = str(old_cfg["remote_gesture_mode"])
        if old_cfg.get("monitor_quality") and not CONFIG.get("monitor_quality"):
            patch["monitor_quality"] = str(old_cfg["monitor_quality"])
        if patch:
            CONFIG.update(patch)
            report["config"] = len(patch)

    # ---------------- 名条 ----------------
    if roster_path.exists() and not report["skipped"]:
        old = _read_json(roster_path)
        if _looks_like_old_roster(old) and STORE.roster_count() == 0:
            pairs = [(n, m) for n, m in _iter_roster(old) if n and m]
            if pairs:
                report["roster"] = STORE.roster_bulk(pairs, replace=False)
            STORE.log("migrate.roster", "导入旧版名条 %d 条" % report["roster"])
            _retire(roster_path)
        elif STORE.roster_count() > 0:
            report["skipped"] = "v3 已有名条，未导入旧文件"

    # ---------------- 叫号记录 ----------------
    if calls_path.exists() and STORE.call_count() == 0:
        old = _read_json(calls_path)
        if isinstance(old, list) and old:
            n = 0
            for c in _iter_calls(old):
                STORE.call_add(c["number"], c["name"], c["note"], c["teacher"], c["phrase"])
                n += 1
            report["calls"] = n
            STORE.log("migrate.calls", "导入旧版记录 %d 条" % n)
            _retire(calls_path)

    # ---------------- 旧提示音 ----------------
    sounds = data_dir / "sounds"
    if sounds.exists() and not CONFIG.get("sound_file"):
        wavs = sorted(sounds.glob("*.wav"))
        if wavs:
            CONFIG.update({"sound_file": str(wavs[0]), "prompt_sound": "custom"})
            report["config"] += 1

    if report["roster"] or report["calls"] or report["config"]:
        STORE.log("migrate.done", str(report))
    return report


def _retire(path: Path) -> None:
    """旧文件改名，保留一份以备查。"""
    try:
        target = path.with_suffix(path.suffix + ".migrated")
        if target.exists():
            target.unlink()
        shutil.move(str(path), str(target))
    except OSError:
        pass
