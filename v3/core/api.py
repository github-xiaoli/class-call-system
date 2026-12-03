"""命令层：整台软件的业务逻辑都在这里。

HTTP 路由和（后面的）WebRTC 数据通道都只是「外壳」——它们把
{cmd, payload} 交给 dispatch()，拿回一个 dict。这样本机页面和手机端
共用同一套逻辑，不存在两套实现对不上的问题。

约定
- 成功返回普通 dict（会被塞进 {ok:true, data:...}）；
- 失败抛 ApiError(code, message)，外壳转成 4xx/5xx 或 data 通道的 error。
"""
from __future__ import annotations

import csv
import io
import os
import threading
import time

from . import netif
from .config import CONFIG, DATA_DIR
from .desk import INPUT, SCREEN
from .fs import FS
from .store import STORE
from .tts import SPEAKER, compose_phrase, voice_options

SOUND_DIR = DATA_DIR / "sounds"

# 只允许在本机（127.0.0.1）调用的命令：改 PIN、重启。
LOCAL_ONLY = {
    "pin.set", "pin.regen", "pin.unblock",
    "app.restart", "app.autostart", "sound.upload",
    "update.start", "update.rollback", "update.channel",
}


class ApiError(Exception):
    def __init__(self, message: str, code: str = "bad_request", status: int = 400, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra


def _need(payload: dict, key: str) -> str:
    val = str((payload or {}).get(key, "") or "").strip()
    if not val:
        raise ApiError("缺少参数：%s" % key)
    return val


# --------------------------------------------------------------------- status
def cmd_status(ctx, payload=None) -> dict:
    from .pin import PIN

    cfg = CONFIG.as_dict()
    return {
        "call_count": STORE.call_count(),
        "today_count": STORE.call_count_today(),
        "roster_count": STORE.roster_count(),
        "teacher": cfg.get("teacher", ""),
        "lan_ips": netif.lan_ips(),
        "port": cfg.get("port"),
        "hostname": cfg.get("hostname", ""),
        "device_name": cfg.get("device_name", ""),
        "device_code": cfg.get("device_code", ""),
        "p2p_enabled": bool(cfg.get("p2p_enabled")),
        "signal_url": cfg.get("signal_url", ""),
        "remote_url": cfg.get("remote_url", ""),
        "pin_required": bool(cfg.get("pin_required_lan")),
        "pin_blocked": PIN.blocked(),
        "device_registered": bool(cfg.get("device_registered")),
        "local": bool(ctx.get("local")),
    }


# --------------------------------------------------------------------- roster
def cmd_roster_list(ctx, payload=None) -> dict:
    return {"roster": STORE.roster_list()}


def cmd_roster_add(ctx, payload) -> dict:
    number = _need(payload, "number")
    name = _need(payload, "name")
    if len(number) > 20 or len(name) > 30:
        raise ApiError("学号或姓名太长")
    STORE.roster_upsert(number, name)
    STORE.log("roster.add", "%s %s" % (number, name))
    return {"number": number, "name": name, "count": STORE.roster_count()}


def cmd_roster_delete(ctx, payload) -> dict:
    STORE.roster_delete(_need(payload, "number"))
    return {"count": STORE.roster_count()}


def cmd_roster_clear(ctx, payload=None) -> dict:
    STORE.roster_clear()
    STORE.log("roster.clear", "清空名条")
    return {"count": 0}


def _parse_csv(text: str) -> list[list[str]]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    if not text.strip():
        return []
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t ")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    return [[c.strip().strip('"') for c in row] for row in rows if any(c.strip() for c in row)]


def cmd_roster_import(ctx, payload) -> dict:
    text = str(payload.get("text") or "")
    rows = _parse_csv(text)
    if not rows:
        raise ApiError("文件里没有读到数据")
    has_header = bool(payload.get("has_header", True))
    body = rows[1:] if has_header and len(rows) > 1 else rows
    ncol = int(payload.get("number_col", 0) or 0)
    mcol = int(payload.get("name_col", 1) or 1)
    mode = str(payload.get("mode", "append"))
    pairs: list[tuple[str, str]] = []
    for row in body:
        if max(ncol, mcol) >= len(row):
            continue
        pairs.append((row[ncol], row[mcol]))
    if not pairs:
        raise ApiError("按选择的列没有读到有效名条")
    n = STORE.roster_bulk(pairs, replace=(mode == "replace"))
    STORE.log("roster.import", "%s：%d 条" % (mode, n))
    return {"imported": n, "count": STORE.roster_count(), "columns": rows[0][:12]}


def cmd_roster_preview(ctx, payload) -> dict:
    rows = _parse_csv(str(payload.get("text") or ""))
    if not rows:
        raise ApiError("文件里没有读到数据")
    has_header = bool(payload.get("has_header", True))
    if has_header and len(rows) > 1:
        head = rows[0]
        body = rows[1:]
        # 表头为空的话给个可读名字，避免下拉框里全是「（空）」
        cols = [(str(h).strip() or "第%d列" % (i + 1)) for i, h in enumerate(head)]
    else:
        body = rows
        cols = ["第%d列" % (i + 1) for i in range(len(rows[0]))]
    return {
        "columns": cols[:12],
        "rows": body[:12],
        "total_rows": len(body),
        "has_header": has_header,
    }


# ----------------------------------------------------------------------- call
def cmd_call(ctx, payload) -> dict:
    cfg = CONFIG.as_dict()
    number = _need(payload, "number")
    name = str(payload.get("name") or "").strip()
    if not name:
        hit = STORE.roster_find(number)
        name = hit["name"] if hit else ""
    if not name:
        raise ApiError("名条里没有 %s 号，请先添加学生或直接填写姓名" % number)
    note = str(payload.get("note") or "").strip()[:60]
    # 没填老师名称不算错误：模板里的 %teacher% 会念成「老师」，先保证能叫号
    teacher = str(payload.get("teacher") or cfg.get("teacher") or "").strip()[:20] or "老师"

    force = bool(payload.get("force"))
    if not force:
        dup = STORE.call_recent_duplicate(number, teacher, int(cfg.get("duplicate_minutes", 5)))
        if dup:
            raise ApiError(
                "%s 号 %s 刚刚叫过一次（%s）" % (number, name, dup["ts"][11:16]),
                code="duplicate",
                status=409,
                duplicate=True,
            )

    phrase = compose_phrase(cfg.get("phrase", ""), number, name, teacher, note)
    rec = STORE.call_add(number, name, note, teacher, phrase)
    SPEAKER.say(phrase, prompt=bool(cfg.get("prompt_enabled")))
    try:
        from . import desktop_ui

        desktop_ui.notify_call(rec)
    except Exception:  # noqa: BLE001
        pass
    return {
        "number": number,
        "name": name,
        "phrase": phrase,
        "call_count": STORE.call_count(),
        "today_count": STORE.call_count_today(),
    }


def cmd_calls_list(ctx, payload) -> dict:
    limit = int((payload or {}).get("limit", 300) or 300)
    return {"calls": STORE.call_list(limit), "total": STORE.call_count()}


def cmd_calls_clear(ctx, payload=None) -> dict:
    STORE.call_clear()
    STORE.log("calls.clear", "清空叫号记录")
    return {"total": 0}


def cmd_message_send(ctx, payload) -> dict:
    text = _need(payload, "text")[:500]
    teacher = str(payload.get("teacher") or CONFIG.get("teacher") or "").strip()[:20]
    STORE.message_add(text, teacher)
    SPEAKER.say(text, prompt=False)
    try:
        from . import desktop_ui

        desktop_ui.notify_message(text, teacher)
    except Exception:  # noqa: BLE001
        pass
    return {"text": text}


# ------------------------------------------------------------------- settings
def cmd_settings_get(ctx, payload=None) -> dict:
    cfg = CONFIG.as_dict()
    return {
        "config": cfg,
        "voices": voice_options(),
        "lan_ips": netif.lan_ips(),
        "local": bool(ctx.get("local")),
    }


def cmd_settings_set(ctx, payload) -> dict:
    patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    if not isinstance(patch, dict):
        raise ApiError("参数格式不对")
    if "port" in patch and int(patch["port"] or 0) != int(CONFIG.get("port")):
        ok, reason = netif.port_free(int(patch["port"]))
        if not ok:
            raise ApiError("端口 %s 用不了：%s" % (patch["port"], reason))
    cfg = CONFIG.update(patch)
    STORE.log("settings.set", ",".join(sorted(patch.keys()))[:200])
    return {"config": cfg}


# ------------------------------------------------------------------------ PIN
def cmd_pin_status(ctx, payload=None) -> dict:
    from .pin import PIN

    return {
        "pin": PIN.plain() if ctx.get("local") else None,
        "updated": PIN.updated,
        "locked": PIN.locked_for(),
    }


def cmd_pin_set(ctx, payload) -> dict:
    from .pin import PIN

    pin = PIN.set_pin(_need(payload, "pin"))
    STORE.log("pin.set", "PIN 已更新")
    return {"pin": pin}


def cmd_pin_regen(ctx, payload=None) -> dict:
    from .pin import PIN

    pin = PIN.regenerate()
    STORE.log("pin.regen", "PIN 已重置")
    return {"pin": pin}


def cmd_pin_unblock(ctx, payload=None) -> dict:
    """本机手动重新开启外部访问（错误次数过多被关掉之后）。"""
    from .pin import PIN

    st = PIN.unblock(rotate=True)
    STORE.log("pin.unblock", "已重新开启外部访问，并换发新 PIN")
    return st


# ------------------------------------------------------------ 管理密码（设备管理）
def _need_admin(payload: dict) -> None:
    """device.* 要带管理令牌；**令牌由 Cloudflare 校验**（本机只转发，不自己判真伪）。"""
    if not str((payload or {}).get("_admin") or ""):
        raise ApiError("需要管理密码", code="need_admin", status=403)


def cmd_admin_login(ctx, payload) -> dict:
    """密码由 Cloudflare Worker 校验（本机不存密码）。"""
    from .device import SignalAPI

    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    st, body = api_.admin_login(str(payload.get("password") or ""))
    if st == 200 and body.get("ok"):
        STORE.log("admin.login", "管理密码验证通过（云端）")
        return {"token": body.get("token", ""), "exp": body.get("exp", 0), "cloud": True}
    STORE.log("admin.login", "管理密码错误（云端）")
    msg = str(body.get("error") or "管理密码不对")
    code = "need_admin" if st == 403 else "bad_admin"
    raise ApiError(msg, code=code, status=st if st in (401, 429, 403) else 401)


def cmd_admin_status(ctx, payload=None) -> dict:
    """密码在云端，本机看不到明文；只告诉前端「由云端校验」。"""
    return {"cloud": True, "password": None, "updated": "", "enabled": True}


def cmd_admin_set(ctx, payload) -> dict:
    from .device import SignalAPI

    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    st, body = api_.admin_set(str(payload.get("_admin") or ""),
                              str(_need(payload, "password")))
    if st == 200 and body.get("ok"):
        STORE.log("admin.set", "管理密码已更新（云端）")
        return {"ok": True, "cloud": True}
    raise ApiError(str(body.get("error") or "改密码失败"), code="bad_admin", status=400)


# -------------------------------------------------------------------- devices
def cmd_device_self(ctx, payload=None) -> dict:
    """返回本机身份（识别码 / 主机名 / 设备名），必要时自动申领主机名。"""
    info = ensure_identity()
    return info


def cmd_device_list(ctx, payload=None) -> dict:
    from .device import SignalAPI, machine_code

    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    token = str((payload or {}).get("_admin") or "")
    st, body = api_.devices(token)
    if st != 200 or not body.get("ok"):
        raise ApiError(str(body.get("error") or "读不到云端设备表"), code="need_admin", status=403)
    self_code = str(CONFIG.get("device_code") or "") or machine_code()
    rows = []
    for d in body.get("devices", []):
        rows.append({
            "code": d.get("code", ""),
            "hostname": d.get("hostname", ""),
            "name": d.get("name", ""),
            "is_self": d.get("code", "") == self_code,
            "created": d.get("created", 0),
        })
    rows.sort(key=lambda r: (not r["is_self"], r["created"]))
    return {"devices": rows, "self_code": self_code,
            "hostname": CONFIG.get("hostname", ""), "device_name": CONFIG.get("device_name", "")}


def cmd_device_add(ctx, payload) -> dict:
    from .device import SignalAPI

    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    token = str(payload.get("_admin") or "")
    st, body = api_.device_add(token, _need(payload, "code").upper(),
                               _need(payload, "hostname").lower(), _need(payload, "name"))
    if st == 200 and body.get("ok"):
        STORE.log("device.add", "云端新建设备 %s" % payload.get("hostname"))
        dev = body.get("device") or {}
        return {"device": {"code": dev.get("code", ""), "hostname": dev.get("hostname", ""),
                           "name": dev.get("name", ""), "is_self": 0}}
    raise ApiError(str(body.get("error") or "新建设备失败"),
                   code="need_admin" if st == 403 else "bad_request", status=st if st != 403 else 403)


def cmd_device_rename(ctx, payload) -> dict:
    from .device import SignalAPI

    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    st, body = api_.device_rename(str(payload.get("_admin") or ""),
                                  _need(payload, "code").upper(), _need(payload, "name"))
    if st == 200 and body.get("ok"):
        STORE.log("device.rename", "云端重命名 %s" % payload.get("name"))
        return {"device": body.get("device") or {}}
    raise ApiError(str(body.get("error") or "重命名失败"),
                   code="need_admin" if st == 403 else "bad_request", status=st if st != 403 else 403)


def cmd_device_delete(ctx, payload) -> dict:
    from .device import SignalAPI, machine_code

    code = _need(payload, "code").upper()
    if code == (str(CONFIG.get("device_code") or "") or machine_code()):
        raise ApiError("本机设备不能删除", status=400)
    api_ = SignalAPI(str(CONFIG.get("signal_url") or ""))
    st, body = api_.device_delete(str(payload.get("_admin") or ""), code)
    if st == 200 and body.get("ok"):
        STORE.log("device.delete", "云端删除设备 %s" % code)
        return {"ok": True}
    raise ApiError(str(body.get("error") or "删除失败"),
                   code="need_admin" if st == 403 else "bad_request", status=st if st != 403 else 403)


def _cmd_device_list_local(ctx, payload=None) -> dict:
    self_info = ensure_identity()
    rows = STORE.device_list()
    if not rows:
        rows = [self_info["device"]]
    return {
        "devices": rows,
        "self_code": self_info["code"],
        "hostname": self_info["hostname"],
        "device_name": self_info["name"],
        "local": bool(ctx.get("local")),
    }


def _cmd_device_add_local(ctx, payload) -> dict:
    from .device import SignalAPI, normalize_hostname, valid_hostname

    code = str(payload.get("code") or "").strip().upper()
    hostname = normalize_hostname(str(payload.get("hostname") or ""))
    name = str(payload.get("name") or "").strip()[:40]
    if not (6 <= len(code) <= 24 and code.isalnum()):
        raise ApiError("设备识别码是 6~24 位字母数字")
    if not valid_hostname(hostname):
        raise ApiError("主机名只能用 4~24 位小写字母、数字、连字符")
    if STORE.device_by_hostname(hostname):
        raise ApiError("这个主机名已经在列表里了")
    api = SignalAPI(CONFIG.get("signal_url"))
    ok, err = api.claim(code, hostname, name or hostname)
    if not ok:
        raise ApiError(err)
    is_self = code == ensure_identity()["code"]
    row = STORE.device_upsert(code, hostname, name or hostname, is_self=is_self)
    if is_self:
        CONFIG.update({"hostname": hostname, "device_name": name or hostname})
    STORE.log("device.add", "%s → %s" % (code, hostname))
    return {"device": row}


def _cmd_device_rename_local(ctx, payload) -> dict:
    code = _need(payload, "code").upper()
    name = _need(payload, "name")[:40]
    row = STORE.device_get(code)
    if not row:
        raise ApiError("没有这个设备")
    row = STORE.device_rename(code, name)
    if row.get("is_self"):
        CONFIG.update({"device_name": name})
    STORE.log("device.rename", "%s → %s" % (code, name))
    return {"device": row}


def _cmd_device_delete_local(ctx, payload) -> dict:
    from .device import SignalAPI

    code = _need(payload, "code").upper()
    row = STORE.device_get(code)
    if not row:
        raise ApiError("没有这个设备")
    if row.get("is_self"):
        raise ApiError("本机设备不能删除")
    SignalAPI(CONFIG.get("signal_url")).release(code, row["hostname"])
    STORE.device_delete(code)
    STORE.log("device.delete", "%s (%s)" % (code, row["hostname"]))
    return {"ok": True}


def cmd_device_reclaim(ctx, payload=None) -> dict:
    """把本机主机名重新申领一次（换了电脑名/重装系统后可能出现不一致）。"""
    info = ensure_identity(force=True)
    return info


_IDENTITY_CACHE: dict = {"ts": 0.0, "data": None}
_IDENTITY_TTL = 300.0


def ensure_identity(force: bool = False) -> dict:
    """确保本机有识别码 + 已申领的主机名，并把记录写进 devices 表。"""
    from .device import SignalAPI, default_hostname, machine_code, normalize_hostname

    now = time.time()
    if not force and _IDENTITY_CACHE["data"] and now - _IDENTITY_CACHE["ts"] < _IDENTITY_TTL:
        return _IDENTITY_CACHE["data"]

    cfg = CONFIG.as_dict()
    code = str(cfg.get("device_code") or "").strip().upper() or machine_code()
    hostname = normalize_hostname(str(cfg.get("hostname") or "")) or default_hostname(code)
    name = str(cfg.get("device_name") or "").strip() or ("%s 教室电脑" % hostname.upper()[-4:])
    patch = {"device_code": code, "hostname": hostname, "device_name": name}
    if any(cfg.get(k) != v for k, v in patch.items()):
        CONFIG.update(patch)
    api = SignalAPI(cfg.get("signal_url"))
    claimed = False
    err = ""
    if force or True:
        ok, err = api.claim(code, hostname, name)
        claimed = ok
        if not ok:
            # 主机名被别人占了：退回默认主机名，保证还能用
            fb = default_hostname(code)
            if fb != hostname:
                ok2, err2 = api.claim(code, fb, name)
                if ok2:
                    hostname, claimed, err = fb, True, ""
                    CONFIG.update({"hostname": hostname})
                else:
                    err = err2 or err
    if claimed:
        CONFIG.update({"device_registered": True})
    row = STORE.device_upsert(code, hostname, name, is_self=True)
    STORE.device_mark_self(code)
    info = {
        "code": code,
        "hostname": hostname,
        "name": name,
        "claimed": claimed,
        "registered": claimed,
        "error": err,
        "device": row,
    }
    _IDENTITY_CACHE["data"] = info
    _IDENTITY_CACHE["ts"] = now
    return info


# ---------------------------------------------------------------------- files
def cmd_fs_drives(ctx, payload=None) -> dict:
    return {"drives": FS.drives()}


def cmd_fs_list(ctx, payload) -> dict:
    return FS.list(_need(payload, "path"))


def cmd_fs_mkdir(ctx, payload) -> dict:
    path = FS.mkdir(_need(payload, "path"), _need(payload, "name"))
    return {"path": path}


def cmd_fs_rename(ctx, payload) -> dict:
    return {"path": FS.rename(_need(payload, "path"), _need(payload, "new_name"))}


def cmd_fs_move(ctx, payload) -> dict:
    return {"path": FS.move(_need(payload, "path"), _need(payload, "dest"))}


def cmd_fs_zip(ctx, payload) -> dict:
    """把文件夹（或单个文件）打包成 zip，放在临时目录，返回路径让前端按块下载。
    payload: {path}
    """
    import tempfile
    import time as _time
    import zipfile
    from pathlib import Path

    path = Path(_need(payload, "path"))
    if not path.exists():
        raise ApiError("路径不存在")
    out_dir = Path(tempfile.gettempdir()) / "cc_zip"
    out_dir.mkdir(parents=True, exist_ok=True)
    # 顺手清掉一天前的旧包，避免临时目录越长越大
    try:
        for old in out_dir.glob("*.zip"):
            if _time.time() - old.stat().st_mtime > 86400:
                old.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass

    base_name = (path.name or "打包") if path.is_dir() else path.stem
    zip_name = "%s.zip" % base_name
    out = out_dir / ("%s-%s" % (_time.strftime("%Y%m%d-%H%M%S"), zip_name))

    count = 0
    total = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as zf:
        if path.is_file():
            zf.write(path, path.name)
            count, total = 1, path.stat().st_size
        else:
            for f in path.rglob("*"):
                if not f.is_file():
                    continue
                try:
                    zf.write(f, f.relative_to(path))
                    count += 1
                    total += f.stat().st_size
                except (PermissionError, OSError):
                    continue
    if count == 0:
        out.unlink(missing_ok=True)
        raise ApiError("这个文件夹是空的")
    return {
        "path": str(out),
        "name": zip_name,
        "size": out.stat().st_size,
        "count": count,
        "raw_size": total,
    }


def cmd_fs_delete(ctx, payload) -> dict:
    FS.delete(_need(payload, "path"))
    return {"ok": True}


def cmd_fs_stat(ctx, payload) -> dict:
    return FS.stat(_need(payload, "path"))


# ------------------------------------------------------------- 班级监控媒体
def cmd_cameras_list(ctx, payload=None) -> dict:
    from .media import list_cameras

    refresh = bool((payload or {}).get("refresh"))
    cfg = CONFIG.as_dict()
    return {
        "cameras": list_cameras(refresh=refresh),
        "index": int(cfg.get("camera_index") or 0),
        "quality": cfg.get("camera_quality") or "standard",
        "fps": int(cfg.get("camera_fps") or 15),
        "mic": bool(cfg.get("mic_enabled", True)),
        "talk": bool(cfg.get("talk_enabled", True)),
    }


def cmd_camera_set(ctx, payload) -> dict:
    patch = {}
    if "index" in payload:
        patch["camera_index"] = int(payload["index"])
    if "quality" in payload:
        q = str(payload["quality"])
        if q not in ("smooth", "standard", "hd"):
            raise ApiError("画质只能是 smooth/standard/hd")
        patch["camera_quality"] = q
    if "fps" in payload:
        patch["camera_fps"] = int(payload["fps"])
    if "mic" in payload:
        patch["mic_enabled"] = bool(payload["mic"])
    if "talk" in payload:
        patch["talk_enabled"] = bool(payload["talk"])
    return {"config": CONFIG.update(patch)}


def cmd_camera_selftest(ctx, payload=None) -> dict:
    """排障用：在服务进程里真拉几帧摄像头画面，看能不能出帧。"""
    import asyncio
    import time

    from .media import CameraTrack

    async def _run():
        tr = CameraTrack.make(int(CONFIG.get("camera_index") or 0),
                              str(CONFIG.get("camera_quality") or "standard"),
                              int(CONFIG.get("camera_fps") or 15))
        out = []
        for i in range(5):
            t0 = time.time()
            try:
                frame = await asyncio.wait_for(tr.recv(), timeout=10)
                out.append({"i": i, "w": frame.width, "h": frame.height,
                            "ms": int((time.time() - t0) * 1000)})
            except Exception as e:  # noqa: BLE001
                out.append({"i": i, "error": "%s: %s" % (type(e).__name__, e)})
                break
        tr.stop()
        return out

    try:
        return {"frames": asyncio.run(_run())}
    except Exception as e:  # noqa: BLE001
        raise ApiError("自检失败：%s" % e, status=500) from e


def cmd_camera_snapshot(ctx, payload=None) -> dict:
    """本机页面的「班级监控」用：直接返回一帧 JPEG（base64），省掉 WebRTC 开销。"""
    import base64

    from .media import CAMERA_LIVE

    cfg = CONFIG.as_dict()
    CAMERA_LIVE.ensure(int(cfg.get("camera_index") or 0),
                       str(cfg.get("camera_quality") or "standard"),
                       int(cfg.get("camera_fps") or 15))
    for _ in range(30):
        jpeg, w, h, ts = CAMERA_LIVE.latest()
        if jpeg:
            return {"w": w, "h": h, "data": base64.b64encode(jpeg).decode("ascii")}
        time.sleep(0.1)
    raise ApiError("摄像头还没有画面（可能被别的程序占用）", status=503)


# --------------------------------------------------- 大文件传输（走 P2P 时用）
# 数据通道一次只适合几十 KB，所以按块读写：手机端循环拉/推，块序由有序通道保证。
_UPLOADS: dict[str, dict] = {}
_UPLOAD_LOCK = threading.Lock()


def cmd_fs_read(ctx, payload) -> dict:
    """按块读文件。payload: {path, off, n}。返回 base64 块。"""
    import base64

    path = _need(payload, "path")
    off = max(0, int(payload.get("off") or 0))
    n = max(1024, min(512 * 1024, int(payload.get("n") or 60_000)))
    st = FS.stat(path)
    if st["is_dir"]:
        raise ApiError("这是一个文件夹，不能直接下载")
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(n)
    return {
        "name": st["name"],
        "size": st["size"],
        "off": off,
        "n": len(data),
        "eof": off + len(data) >= st["size"],
        "data": base64.b64encode(data).decode("ascii"),
    }


def cmd_fs_write(ctx, payload) -> dict:
    """按块写文件（手机上传来）。payload: {dir, name, off, data, eof}。"""
    import base64

    directory = _need(payload, "dir")
    name = _need(payload, "name")
    off = int(payload.get("off") or 0)
    key = "%s|%s" % (directory, name)
    with _UPLOAD_LOCK:
        rec = _UPLOADS.get(key)
        if rec is None:
            if "/" in name or "\\" in name:
                # 文件夹上传：name 里带相对路径（如 资料/图片/a.png），先把目录建出来
                from pathlib import Path as _P

                target = _P(directory) / name.replace("\\", "/")
                target.parent.mkdir(parents=True, exist_ok=True)
            else:
                target = FS.child(directory, name)
            FS._writable(target)
            tmp = target.with_name(target.name + ".part")
            rec = {"tmp": tmp, "target": target, "written": 0}
            _UPLOADS[key] = rec
            tmp.write_bytes(b"")
        if off != rec["written"]:
            del _UPLOADS[key]
            raise ApiError("分块顺序不对，已中止这次上传")
        blob = base64.b64decode(payload.get("data") or "")
        with open(rec["tmp"], "ab") as f:
            f.write(blob)
        rec["written"] += len(blob)
        if payload.get("eof"):
            os.replace(rec["tmp"], rec["target"])
            size = rec["written"]
            del _UPLOADS[key]
            STORE.log("fs.upload", "%s (%d 字节, P2P)" % (rec["target"], size))
            return {"name": name, "size": size, "done": True}
        return {"name": name, "written": rec["written"], "done": False}


def cmd_auth_login(ctx, payload) -> dict:
    """P2P 通道上的 PIN 登录：数据通道建立后先过这一关。"""
    from .pin import PIN

    pin = "".join(ch for ch in str(payload.get("pin", "")) if ch.isdigit())
    ok, msg = PIN.verify(pin)
    if not ok:
        STORE.log("pin.fail", "P2P %s" % msg)
        raise ApiError(msg, code="bad_pin", status=401)
    STORE.log("pin.ok", "P2P 设备通过 PIN")
    return {"ok": True, "expires": 7 * 24 * 3600}


# ------------------------------------------------------------- screen & input
def cmd_screen_size(ctx, payload=None) -> dict:
    data = SCREEN.size()
    data["quality"] = CONFIG.get("monitor_quality")
    return data


def cmd_screen_snapshot(ctx, payload=None) -> dict:
    """给远控用的单帧快照（base64 JPEG）。画面走数据通道比视频轨稳得多。"""
    import base64
    from io import BytesIO

    from PIL import Image

    from .rtc import SCREEN

    q = str((payload or {}).get("quality") or CONFIG.get("screen_quality") or "standard")
    arr, w, h = SCREEN.frame(q)
    img = Image.frombytes("RGBA", (w, h), arr.data, "raw", "BGRA").convert("RGB")
    # 校外带宽宝贵：宽度压到 1280、质量 62，一帧约 60~90KB，9fps 也就 0.6MB/s
    max_w = int((payload or {}).get("max_width") or 1280)
    if w > max_w:
        nh = int(h * max_w / float(w))
        img = img.resize((max_w, nh), Image.BILINEAR)
        w, h = max_w, nh
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=62)
    return {"w": w, "h": h, "data": base64.b64encode(buf.getvalue()).decode("ascii")}


def cmd_screen_set(ctx, payload) -> dict:
    q = str(payload.get("quality") or "standard")
    return {"config": CONFIG.update({"monitor_quality": q})}


def cmd_input(ctx, payload) -> dict:
    ev = payload.get("event") if isinstance(payload.get("event"), dict) else payload
    if not isinstance(ev, dict):
        raise ApiError("输入事件格式不对")
    try:
        return INPUT.handle(ev)
    except Exception as e:  # noqa: BLE001
        raise ApiError("注入失败：%s" % e, status=500) from e


def cmd_input_combo(ctx, payload) -> dict:
    keys = payload.get("keys") or []
    if not isinstance(keys, list):
        raise ApiError("keys 必须是数组")
    return INPUT.combo([str(k) for k in keys])


# ----------------------------------------------------------------------- logs
def cmd_logs_list(ctx, payload) -> dict:
    return {"logs": STORE.log_list(int((payload or {}).get("limit", 300) or 300))}


def cmd_logs_clear(ctx, payload=None) -> dict:
    STORE.log_clear()
    return {"ok": True}


# ----------------------------------------------------------------------- P2P
def cmd_p2p_status(ctx, payload=None) -> dict:
    cfg = CONFIG.as_dict()
    state = {"enabled": bool(cfg.get("p2p_enabled")), "room": cfg.get("room", "")}
    try:
        from .rtc import HOST

        state.update(HOST.status())
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    return state


def cmd_p2p_start(ctx, payload=None) -> dict:
    from .rtc import HOST

    cfg = CONFIG.update({"p2p_enabled": True})
    HOST.start()
    return {"config": cfg, "status": HOST.status()}


def cmd_p2p_stop(ctx, payload=None) -> dict:
    from .rtc import HOST

    cfg = CONFIG.update({"p2p_enabled": False})
    HOST.stop()
    return {"config": cfg, "status": HOST.status()}


# --------------------------------------------------------------------- 升级
def cmd_update_state(ctx, payload=None) -> dict:
    from .updater import APP_VERSION, UPDATER

    st = UPDATER.state()
    st["version"] = APP_VERSION
    return st


def cmd_update_check(ctx, payload=None) -> dict:
    from .updater import UPDATER

    return UPDATER.check()


def cmd_update_start(ctx, payload=None) -> dict:
    from .updater import UPDATER

    return UPDATER.start()


def cmd_update_channel(ctx, payload) -> dict:
    from .updater import CHANNELS

    ch = str(payload.get("channel") or "").lower()
    if ch not in CHANNELS:
        raise ApiError("没有这个通道")
    CONFIG.update({"update_channel": ch})
    STORE.log("update.channel", ch)
    return {"channel": ch}


def cmd_update_rollback(ctx, payload=None) -> dict:
    from .updater import UPDATER

    return UPDATER.rollback()


# -------------------------------------------------------------------- restart
def cmd_app_restart(ctx, payload=None) -> dict:
    def _later():
        import time

        time.sleep(0.6)
        os._exit(3)  # run.py 的看门狗会重新拉起

    threading.Thread(target=_later, daemon=True).start()
    return {"ok": True, "message": "正在重启"}


def cmd_app_autostart(ctx, payload=None) -> dict:
    """查询 / 开关开机自启。payload: {enable: true|false}。"""
    from . import startup

    if "enable" in (payload or {}):
        res = startup.enable() if payload.get("enable") else startup.disable()
        CONFIG.update({"autostart": bool(res.get("enabled"))})
        STORE.log("app.autostart", "开启" if res.get("enabled") else "关闭")
        return res
    return {"enabled": startup.is_enabled(), "path": str(startup._lnk_path())}


def cmd_sound_upload(ctx, payload) -> dict:
    """payload 里带 path（已保存好的 wav 绝对路径）。"""
    path = _need(payload, "path")
    if not path.lower().endswith(".wav"):
        raise ApiError("只支持 .wav 提示音")
    cfg = CONFIG.update({"sound_file": path, "prompt_sound": "custom"})
    return {"config": cfg}


def _device_guard(fn):
    """给 device.* 套一层管理令牌校验。"""
    def wrapped(ctx, payload=None):
        _need_admin(payload or {})
        return fn(ctx, payload or {})
    return wrapped


COMMANDS = {
    "status": cmd_status,
    "roster.list": cmd_roster_list,
    "roster.add": cmd_roster_add,
    "roster.delete": cmd_roster_delete,
    "roster.clear": cmd_roster_clear,
    "roster.import": cmd_roster_import,
    "roster.preview": cmd_roster_preview,
    "call": cmd_call,
    "calls.list": cmd_calls_list,
    "calls.clear": cmd_calls_clear,
    "message.send": cmd_message_send,
    "settings.get": cmd_settings_get,
    "settings.set": cmd_settings_set,
    "pin.status": cmd_pin_status,
    "pin.set": cmd_pin_set,
    "pin.regen": cmd_pin_regen,
    "pin.unblock": cmd_pin_unblock,
    "admin.login": cmd_admin_login,
    "admin.status": cmd_admin_status,
    "admin.set": cmd_admin_set,
    "device.self": _device_guard(cmd_device_self),
    "device.list": _device_guard(cmd_device_list),
    "device.add": _device_guard(cmd_device_add),
    "device.rename": _device_guard(cmd_device_rename),
    "device.delete": _device_guard(cmd_device_delete),
    "device.reclaim": _device_guard(cmd_device_reclaim),
    "fs.drives": cmd_fs_drives,
    "fs.list": cmd_fs_list,
    "fs.mkdir": cmd_fs_mkdir,
    "fs.rename": cmd_fs_rename,
    "fs.move": cmd_fs_move,
    "fs.delete": cmd_fs_delete,
    "fs.stat": cmd_fs_stat,
    "cameras.list": cmd_cameras_list,
    "camera.set": cmd_camera_set,
    "camera.snapshot": cmd_camera_snapshot,
    "camera.selftest": cmd_camera_selftest,
    "fs.read": cmd_fs_read,
    "fs.write": cmd_fs_write,
    "fs.zip": cmd_fs_zip,
    "auth.login": cmd_auth_login,
    "screen.size": cmd_screen_size,
    "screen.snapshot": cmd_screen_snapshot,
    "screen.set": cmd_screen_set,
    "input": cmd_input,
    "input.combo": cmd_input_combo,
    "logs.list": cmd_logs_list,
    "logs.clear": cmd_logs_clear,
    "p2p.status": cmd_p2p_status,
    "p2p.start": cmd_p2p_start,
    "p2p.stop": cmd_p2p_stop,
    "app.restart": cmd_app_restart,
    "update.state": cmd_update_state,
    "update.check": cmd_update_check,
    "update.start": cmd_update_start,
    "update.channel": cmd_update_channel,
    "update.rollback": cmd_update_rollback,
    "app.autostart": cmd_app_autostart,
    "sound.upload": cmd_sound_upload,
}


def dispatch(cmd: str, payload: dict | None = None, ctx: dict | None = None) -> dict:
    ctx = ctx or {}
    fn = COMMANDS.get(str(cmd))
    if fn is None:
        raise ApiError("没有这个命令：%s" % cmd, code="unknown_command", status=404)
    if cmd in LOCAL_ONLY and not ctx.get("local"):
        raise ApiError("这个操作只能在教室电脑本机上做", code="local_only", status=403)
    payload = payload if isinstance(payload, dict) else {}
    try:
        return fn(ctx, payload)
    except ApiError:
        raise
    except FileNotFoundError as e:
        raise ApiError(str(e), code="not_found", status=404) from e
    except (PermissionError, FileExistsError, NotADirectoryError, ValueError) as e:
        raise ApiError(str(e), code="bad_request", status=400) from e
    except Exception as e:  # noqa: BLE001
        raise ApiError("%s: %s" % (type(e).__name__, e), code="internal", status=500) from e
