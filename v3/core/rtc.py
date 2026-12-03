"""P2P 直连主机：教室电脑 = WebRTC 主机，手机 = 观看端。

三条红线都在这里体现：
- **不用 TURN**：只给 STUN，连不上就明确报错，绝不偷偷中继；
- **不用 mDNS**：主机不广播、不解析 `.local`，房间号 + 信令服务器负责互相找到；
- **数据不出内网也出不来服务器**：音视频是 P2P 媒体轨道，命令、文件走 P2P 数据通道，
  信令服务器只转发 SDP/ICE，不碰内容。

协议（和已部署的 Cloudflare Worker 对齐）：
    主机 → wss://signal/ws?role=host&id=xxx&room=<主机名>
    收到 viewer-join(id) → 建 RTCPeerConnection、加屏幕轨道、建 "cc" 数据通道、发 offer
    收到 answer / ice        → 常规设置
数据通道内的消息：
    {"t":"rpc","id":1,"cmd":"call","payload":{...}}  → {"t":"rpc-res","id":1,"ok":true,"data":{...}}
    {"t":"auth","pin":"915068"}                     → 未通过前只能发 auth / hello / ping
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid

from .api import ApiError, dispatch
from .config import CONFIG
from .desk import SCREEN
from .store import STORE

# Cloudflare 的 STUN 和信令在同一张网上，国内可达；Google 的在国内经常不可达，
# 一旦不可达 aiortc 会等到超时才继续，连接就慢好几秒。所以只保留 Cloudflare，
# 需要的话可以在 config.json 里用 stun_urls 覆盖。
STUN = [
    "stun:stun.cloudflare.com:3478",
]

# 未登录时也允许的命令
ALLOWED_BEFORE_AUTH = {"auth.login", "status", "screen.size"}


def _signal_ws_url(hostname: str, host_id: str, code: str = "") -> str:
    base = str(CONFIG.get("signal_url") or "wss://signal.xhzx.qzz.io").rstrip("/")
    if not base.endswith("/ws"):
        base = base + "/ws"
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return "%s?role=host&id=%s&name=%s&room=%s&code=%s" % (
        base,
        host_id,
        "classroom",
        hostname,
        code,
    )


def _make_track(quality: str):
    """延迟导入 aiortc：没装也不影响局域网功能。"""
    import av
    from aiortc.mediastreams import VideoStreamTrack

    class ScreenTrack(VideoStreamTrack):
        kind = "video"
        # 屏幕共享不需要 30fps：10fps 足够看清，CPU 占用降到三分之一
        min_interval = 0.1

        def __init__(self, q: str):
            super().__init__()
            self._q = q
            self._last = 0.0

        async def recv(self):
            pts, time_base = await self.next_timestamp()
            gap = time.monotonic() - self._last
            if gap < self.min_interval:
                await asyncio.sleep(self.min_interval - gap)
            self._last = time.monotonic()
            loop = asyncio.get_running_loop()
            arr, w, h = await loop.run_in_executor(None, SCREEN.frame, self._q)
            frame = av.VideoFrame.from_ndarray(arr, format="bgra")
            frame.pts = pts
            frame.time_base = time_base
            return frame

    return ScreenTrack(quality)


class Peer:
    def __init__(self, pc, viewer_id: str, name: str = ""):
        self.pc = pc
        self.id = viewer_id
        self.name = name
        self.authorized = False
        self.dc = None
        self.created = time.time()
        # 媒体：屏幕默认推，摄像头/麦克风由手机端按需申请
        self.want = {"screen": True, "camera": False, "mic": False, "talk": False}
        self.tracks = {}          # kind -> track
        self.speaker = None       # 对讲用的扬声器
        self.sink_task = None

    def info(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "authorized": self.authorized,
            "channel": bool(self.dc and self.dc.readyState == "open"),
            "media": dict(self.want),
        }


class RtcHost:
    def __init__(self):
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._peers: dict[str, Peer] = {}
        self._ws = None
        self._running = False
        self._error = ""
        self._host_id = "cc-" + uuid.uuid4().hex[:8]
        # 必须是可重入锁：start()/stop() 内部会调用 status()，普通 Lock 会把自己锁死
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 控制
    def start(self) -> dict:
        with self._lock:
            already = self._running
            if not already:
                try:
                    import aiortc  # noqa: F401
                except ImportError:
                    self._error = "没有安装 aiortc，无法启用 P2P（pip install aiortc）"
                    self._running = False
                    return self.status()
                self._running = True
                self._error = ""
                self._thread = threading.Thread(target=self._run, name="rtc-host", daemon=True)
                self._thread.start()
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            self._running = False
        loop = self._loop
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
        return self.status()

    def status(self) -> dict:
        with self._lock:
            peers = [p.info() for p in self._peers.values()]
            return {
                "enabled": self._running,
                "connected": any(p["channel"] for p in peers),
                "peers": len(peers),
                "peer_list": peers,
                "hostname": CONFIG.get("hostname", ""),
                "error": self._error,
                "host_id": self._host_id,
            }

    # ------------------------------------------------------------- 事件循环
    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001
            self._error = "%s: %s" % (type(e).__name__, e)
            STORE.log("p2p.error", self._error)
        finally:
            self._running = False
            try:
                self._loop.close()
            except Exception:  # noqa: BLE001
                pass

    async def _main(self) -> None:
        import aiohttp

        while self._running:
            room = str(CONFIG.get("hostname") or "")
            if not room:
                # 还没申领到主机名：这里自己补一次（正常流程在启动时已经申领好）
                try:
                    from .api import ensure_identity

                    room = str(ensure_identity().get("hostname") or "")
                except Exception:  # noqa: BLE001
                    room = ""
                if not room:
                    await asyncio.sleep(3)
                    continue
            code = str(CONFIG.get("device_code") or "")
            if not code:
                try:
                    from .api import ensure_identity

                    code = str(ensure_identity().get("code") or "")
                except Exception:  # noqa: BLE001
                    code = ""
            url = _signal_ws_url(room, self._host_id, code)
            try:
                # 注意：一定要把「读超时」关掉，否则空闲 15 秒就会把信令连接掐断，
                # 手机进来时正好撞上重连窗口，会看不到主机。
                timeout = aiohttp.ClientTimeout(total=None, connect=15, sock_read=None)
                async with aiohttp.ClientSession(timeout=timeout) as sess:
                    async with sess.ws_connect(url, heartbeat=None) as ws:
                        self._ws = ws
                        self._error = ""
                        STORE.log("p2p.signal", "已连接信令，房间 %s" % room)
                        ping_task = asyncio.ensure_future(self._ping(ws))
                        try:
                            async for msg in ws:
                                if msg.type == aiohttp.WSMsgType.TEXT:
                                    await self._on_signal(json.loads(msg.data))
                                elif msg.type in (
                                    aiohttp.WSMsgType.CLOSED,
                                    aiohttp.WSMsgType.ERROR,
                                ):
                                    break
                        finally:
                            ping_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self._error = "信令连接失败：%s" % e
            finally:
                self._ws = None
                # 信令断了**不要**顺手把所有 peer 杀掉：信令只负责「牵线」，
                # peer 一旦建好就与信令无关。以前每次信令抖动重连都会打断
                # 正在握手的连接，表现就是手机端一直「打洞失败」。
            if self._running:
                await asyncio.sleep(3)

    async def _ping(self, ws) -> None:
        try:
            while True:
                await asyncio.sleep(20)
                await ws.send_json({"type": "ping", "t": int(time.time())})
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            pass

    async def _shutdown(self) -> None:
        ws = self._ws
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        await self._close_all_peers()

    async def _close_all_peers(self) -> None:
        for peer in list(self._peers.values()):
            try:
                await peer.pc.close()
            except Exception:  # noqa: BLE001
                pass
        self._peers.clear()

    # --------------------------------------------------------------- 信令处理
    async def _on_signal(self, data: dict) -> None:
        kind = data.get("type")
        if kind == "welcome":
            # 主机上线时，Worker 会把「已经在房间里的手机」一次性告诉我们，
            # 这些设备不会再有 viewer-join 事件，所以这里要主动建连接。
            for v in data.get("viewers") or []:
                if isinstance(v, dict) and v.get("id"):
                    await self._create_peer(str(v["id"]), str(v.get("name") or ""))
            return
        if kind in ("pong", "host-join"):
            return
        if kind == "viewer-join":
            await self._create_peer(str(data.get("id")), str(data.get("name") or ""))
        elif kind == "viewer-leave":
            await self._drop_peer(str(data.get("id")))
        elif kind == "offer":
            peer = self._peers.get(str(data.get("from")))
            if peer:
                from aiortc import RTCSessionDescription

                sdp = data.get("sdp") or {}
                await peer.pc.setRemoteDescription(
                    RTCSessionDescription(sdp=sdp.get("sdp", ""), type="offer")
                )
                answer = await peer.pc.createAnswer()
                await peer.pc.setLocalDescription(answer)
                await self._send(
                    {
                        "type": "answer",
                        "to": peer.id,
                        "sdp": {"type": peer.pc.localDescription.type,
                                "sdp": peer.pc.localDescription.sdp},
                    }
                )
        elif kind == "answer":
            peer = self._peers.get(str(data.get("from")))
            if peer:
                from aiortc import RTCSessionDescription

                sdp = data.get("sdp") or {}
                await peer.pc.setRemoteDescription(
                    RTCSessionDescription(sdp=sdp.get("sdp", ""), type=sdp.get("type", "answer"))
                )
        elif kind == "ice":
            peer = self._peers.get(str(data.get("from")))
            cand = data.get("candidate")
            if peer and cand:
                try:
                    from aiortc.sdp import candidate_from_sdp

                    raw = str(cand.get("candidate") or "")
                    if raw.startswith("candidate:"):
                        raw = raw.split(":", 1)[1]
                    obj = candidate_from_sdp(raw)
                    obj.sdpMid = cand.get("sdpMid")
                    obj.sdpMLineIndex = cand.get("sdpMLineIndex")
                    await peer.pc.addIceCandidate(obj)
                except Exception:  # noqa: BLE001  个别候选解析失败不影响整体
                    pass
        elif kind == "error":
            msg = str(data.get("message") or "信令拒绝")
            self._error = msg
            STORE.log("p2p.reject", msg)
            if "未在云端登记" in msg or "缺少设备识别码" in msg:
                ok = False
                try:
                    from .api import ensure_identity

                    info = ensure_identity(force=True)
                    ok = bool(info.get("claimed"))
                    STORE.log("p2p.reclaim", "重新申领：%s" % ("成功" if ok else info.get("error")))
                except Exception as exc:  # noqa: BLE001
                    STORE.log("p2p.reclaim", "重新申领失败：%s" % exc)
                if not ok:
                    CONFIG.update({"device_registered": False})
                    try:
                        from . import desktop_ui

                        desktop_ui.notify_error(
                            "服务器上还没有这台电脑的设备记录，校外连接已被拒绝。",
                            "1) 打开本机「设备管理」，点「重新申领本机主机名」；\n"
                            "2) 确认这台电脑能上网（要访问 signal.xhzx.qzz.io）；\n"
                            "3) 申领成功后，手机用页面上显示的主机名 + PIN 连接。",
                        )
                    except Exception:  # noqa: BLE001
                        pass
                await asyncio.sleep(3)

    async def _drop_peer(self, viewer_id: str) -> None:
        peer = self._peers.pop(viewer_id, None)
        if not peer:
            return
        for kind, track in list(peer.tracks.items()):
            try:
                track.stop()
            except Exception:  # noqa: BLE001
                pass
        peer.tracks.clear()
        if peer.speaker:
            try:
                peer.speaker.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            await peer.pc.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            from . import desktop_ui

            desktop_ui.remote_off()
        except Exception:  # noqa: BLE001
            pass

    async def _create_peer(self, viewer_id: str, name: str) -> None:
        from .pin import PIN

        if PIN.blocked():
            STORE.log("p2p.reject", "外部访问已关闭，拒绝新设备：%s" % (name or viewer_id[:8]))
            return
        from aiortc import (
            RTCConfiguration,
            RTCIceServer,
            RTCPeerConnection,
        )

        await self._drop_peer(viewer_id)
        cfg = RTCConfiguration(iceServers=[RTCIceServer(urls=STUN)])
        pc = RTCPeerConnection(cfg)
        peer = Peer(pc, viewer_id, name)

        # 观众 id 的后缀说明它要什么：_c = 摄像头+麦克风（班级监控），_s = 屏幕（远程控制）
        wants_camera = viewer_id.endswith("_c")
        if wants_camera:
            # 画面走「JPEG 快照 + 数据通道」（更稳），媒体轨道只推教室麦克风的声音
            from .media import MicTrackSource

            peer.want["screen"] = False
            peer.want["camera"] = True
            if CONFIG.get("mic_enabled", True):
                try:
                    mic = MicTrackSource.make()
                    pc.addTrack(mic)
                    peer.tracks["mic"] = mic
                    peer.want["mic"] = True
                except Exception as e:  # noqa: BLE001
                    STORE.log("p2p.mic", "麦克风打不开：%s" % e)
        else:
            quality = str(CONFIG.get("monitor_quality") or "standard")
            screen = _make_track(quality)
            pc.addTrack(screen)
            peer.tracks["screen"] = screen
        dc = pc.createDataChannel("cc", ordered=True)
        peer.dc = dc

        @pc.on("track")
        def _on_track(track):
            asyncio.ensure_future(self._on_remote_track(peer, track))

        @dc.on("message")
        def _on_message(message):
            asyncio.ensure_future(self._on_dc(peer, message))

        @pc.on("icecandidate")
        async def _on_ice(candidate):
            if candidate and self._ws is not None:
                await self._send(
                    {
                        "type": "ice",
                        "to": viewer_id,
                        "candidate": {
                            "candidate": candidate.candidate,
                            "sdpMid": candidate.sdpMid,
                            "sdpMLineIndex": candidate.sdpMLineIndex,
                        },
                    }
                )

        @pc.on("connectionstatechange")
        async def _on_state():
            if pc.connectionState in ("failed", "closed", "disconnected"):
                STORE.log("p2p.peer", "%s 连接状态 %s" % (viewer_id[:8], pc.connectionState))
                if pc.connectionState != "disconnected":
                    await self._drop_peer(viewer_id)

        self._peers[viewer_id] = peer

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        await self._send(
            {
                "type": "offer",
                "to": viewer_id,
                "sdp": {"type": pc.localDescription.type, "sdp": pc.localDescription.sdp},
            }
        )
        STORE.log("p2p.peer", "新设备接入：%s" % (name or viewer_id[:8]))

    # ------------------------------------------------------------- 媒体控制
    async def _set_media(self, peer: Peer, want: dict) -> dict:
        """手机要/不要摄像头、麦克风。变更多了就重新协商一次。"""
        from .media import CameraTrack, MicTrackSource

        changed = False
        quality = str(CONFIG.get("camera_quality") or "standard")
        fps = int(CONFIG.get("camera_fps") or 15)
        index = int(CONFIG.get("camera_index") or 0)

        if want.get("camera") and "camera" not in peer.tracks:
            try:
                track = CameraTrack.make(index, quality, fps)
                peer.pc.addTrack(track)
                peer.tracks["camera"] = track
                peer.want["camera"] = True
                changed = True
            except Exception as e:  # noqa: BLE001
                raise ApiError("摄像头打不开：%s" % e, status=500) from e
        elif not want.get("camera") and "camera" in peer.tracks:
            track = peer.tracks.pop("camera")
            try:
                peer.pc.removeTrack(track)
                track.stop()
            except Exception:  # noqa: BLE001
                pass
            peer.want["camera"] = False
            changed = True

        if want.get("mic") and "mic" not in peer.tracks:
            try:
                track = MicTrackSource.make()
                peer.pc.addTrack(track)
                peer.tracks["mic"] = track
                peer.want["mic"] = True
                changed = True
            except Exception as e:  # noqa: BLE001
                raise ApiError("麦克风打不开：%s" % e, status=500) from e
        elif not want.get("mic") and "mic" in peer.tracks:
            track = peer.tracks.pop("mic")
            try:
                peer.pc.removeTrack(track)
                track.stop()
            except Exception:  # noqa: BLE001
                pass
            peer.want["mic"] = False
            changed = True

        if want.get("screen") is not None:
            peer.want["screen"] = bool(want.get("screen"))

        if changed:
            await self._renegotiate(peer)
        return {"media": dict(peer.want)}

    async def _renegotiate(self, peer: Peer) -> None:
        offer = await peer.pc.createOffer()
        await peer.pc.setLocalDescription(offer)
        await self._send(
            {
                "type": "offer",
                "to": peer.id,
                "sdp": {"type": peer.pc.localDescription.type,
                        "sdp": peer.pc.localDescription.sdp},
            }
        )

    async def _on_remote_track(self, peer: Peer, track) -> None:
        """接收手机推来的音频（对讲）。"""
        if track.kind != "audio":
            return
        from .media import SpeakerSink

        peer.want["talk"] = True
        try:
            from . import desktop_ui

            desktop_ui.remote_on((peer.name or "手机") + "（对讲）")
        except Exception:  # noqa: BLE001
            pass
        sink = SpeakerSink()
        sink.open()
        peer.speaker = sink
        STORE.log("p2p.talk", "对讲开始：%s" % (peer.name or peer.id[:8]))
        try:
            while True:
                frame = await track.recv()
                try:
                    arr = frame.to_ndarray()
                    if getattr(arr, "ndim", 1) > 1:
                        arr = arr.mean(axis=0)
                    sink.write(arr.astype("int16").tobytes())
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        finally:
            peer.want["talk"] = False
            try:
                sink.close()
            except Exception:  # noqa: BLE001
                pass
            STORE.log("p2p.talk", "对讲结束")

    async def _send(self, obj: dict) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send_json(obj)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------- 数据通道（RPC）
    async def _drop_all(self) -> None:
        for vid in list(self._peers):
            await self._drop_peer(vid)

    async def _on_dc(self, peer: Peer, message) -> None:
        if isinstance(message, (bytes, bytearray)):
            return
        try:
            req = json.loads(message)
        except ValueError:
            return
        kind = req.get("t", "rpc")

        if kind == "ping":
            self._dc_send(peer, {"t": "pong", "ts": req.get("ts")})
            return

        req_id = req.get("id")
        cmd = str(req.get("cmd") or "")
        payload = req.get("payload") or {}

        if kind == "auth":
            cmd, payload = "auth.login", {"pin": req.get("pin")}

        from .pin import PIN

        if PIN.blocked():
            self._dc_send(
                peer,
                {"t": "rpc-res", "id": req_id, "ok": False, "code": "external_blocked",
                 "error": "外部访问已关闭，请到教室电脑本机重新开启"},
            )
            return

        if cmd not in ALLOWED_BEFORE_AUTH and not peer.authorized:
            self._dc_send(
                peer,
                {"t": "rpc-res", "id": req_id, "ok": False, "code": "need_login",
                 "error": "需要先输入 PIN 码"},
            )
            return

        # 媒体开关要带 peer 状态，单独处理
        if cmd == "media.set":
            try:
                data = await self._set_media(peer, payload if isinstance(payload, dict) else {})
                self._dc_send(peer, {"t": "rpc-res", "id": req_id, "ok": True, "data": data})
            except ApiError as e:
                self._dc_send(peer, {"t": "rpc-res", "id": req_id, "ok": False,
                                     "error": e.message, "code": e.code})
            return
        if cmd == "media.state":
            self._dc_send(peer, {"t": "rpc-res", "id": req_id, "ok": True,
                                 "data": {"media": dict(peer.want)}})
            return

        ctx = {"local": False, "p2p": True, "peer": peer.id}
        loop = asyncio.get_running_loop()
        try:
            data = await loop.run_in_executor(None, lambda: dispatch(cmd, payload, ctx))
            if cmd == "auth.login":
                peer.authorized = True
                STORE.log("p2p.auth", "设备已通过 PIN：%s" % (peer.name or peer.id[:8]))
            self._dc_send(peer, {"t": "rpc-res", "id": req_id, "ok": True, "data": data})
        except ApiError as e:
            self._dc_send(
                peer,
                {"t": "rpc-res", "id": req_id, "ok": False, "error": e.message, "code": e.code},
            )
        except Exception as e:  # noqa: BLE001
            self._dc_send(
                peer,
                {"t": "rpc-res", "id": req_id, "ok": False,
                 "error": "%s: %s" % (type(e).__name__, e), "code": "internal"},
            )

    def _dc_send(self, peer: Peer, obj: dict) -> None:
        dc = peer.dc
        if dc is None or dc.readyState != "open":
            return
        try:
            dc.send(json.dumps(obj, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass


HOST = RtcHost()
