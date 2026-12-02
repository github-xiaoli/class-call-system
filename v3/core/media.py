"""班级监控用的媒体源：摄像头画面 / 麦克风声音 / 对讲扬声器。

都用「按需打开、用完就关」的方式：
- 没人看监控时不碰摄像头，摄像机指示灯不亮；
- 停止查看或浏览器断开，立刻释放设备；
- 断网/设备被占用时给出人话错误，而不是抛栈。
"""
from __future__ import annotations

import queue
import threading
import time

QUALITY = {
    # 手机端画质档位：宽上限, 推荐 fps
    "smooth": (640, 15),
    "standard": (1024, 20),
    "hd": (1600, 25),
}

_CAM_CACHE: dict = {"ts": 0.0, "list": []}


def camera_names() -> list[str]:
    """取摄像头的真实名称（DirectShow 枚举顺序，和 OpenCV 的 index 一致）。"""
    try:
        from pygrabber.dshow_graph import FilterGraph

        names = [str(n).strip() for n in FilterGraph().get_input_devices()]
        if names:
            return names
    except Exception:  # noqa: BLE001
        pass
    # 退路：WMI 里列系统摄像头（顺序可能不完全一致，但名字是真的）
    try:
        import subprocess

        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPClass -in @('Camera','Image') } | "
             "Select-Object -ExpandProperty Name"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        names = [x.strip() for x in (out.stdout or "").splitlines() if x.strip()]
        if names:
            return names
    except Exception:  # noqa: BLE001
        pass
    return []


def list_cameras(max_index: int = 6, refresh: bool = False) -> list[dict]:
    """探测可用摄像头（结果缓存 30 秒，探测本身要 0.3~1 秒）。"""
    now = time.time()
    if not refresh and _CAM_CACHE["list"] and now - _CAM_CACHE["ts"] < 30:
        return _CAM_CACHE["list"]
    out: list[dict] = []
    names = camera_names()
    try:
        import cv2
    except ImportError:
        return [{"index": 0, "name": names[0] if names else "默认摄像头"}]

    def label(i: int) -> str:
        return names[i] if 0 <= i < len(names) else "摄像头 %d" % (i + 1)
    for i in range(max_index):
        cap = None
        try:
            cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
            if cap and cap.isOpened():
                ok, _ = cap.read()
                if ok:
                    out.append({"index": i, "name": label(i)})
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                if cap:
                    cap.release()
            except Exception:  # noqa: BLE001
                pass
    if not out:
        out = [{"index": 0, "name": names[0] if names else "默认摄像头"}]
    elif names:
        # 探测失败但名字表里有更多项：把名字表里没打开成功的那几项也标出来（仅展示，不选）
        opened = {c["index"] for c in out}
        for i, nm in enumerate(names):
            if i not in opened and i < max_index:
                pass
    _CAM_CACHE["list"] = out
    _CAM_CACHE["ts"] = now
    return out


class CameraSource:
    """一个摄像头句柄。

    刻意不做「按索引共享句柄」的池子：之前共享时，前一个观看者断开会把句柄 release 掉，
    正在用它的新连接就再也读不到帧（表现是画面卡在第 5 帧）。宁可多开一个句柄，
    打不开时明确报错，也不要悄悄坏掉。
    """

    def __init__(self, index: int = 0, quality: str = "standard"):
        self.index = int(index)
        self.quality = quality if quality in QUALITY else "standard"
        self._cap = None
        self._lock = threading.Lock()

    def open(self):
        import cv2

        cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
        if not cap or not cap.isOpened():
            cap2 = cv2.VideoCapture(self.index)
            if not cap2 or not cap2.isOpened():
                raise RuntimeError("打不开摄像头 %d（可能被别的程序占用）" % self.index)
            cap = cap2
        # 先读两帧热身，避免第一帧是黑的/花的
        for _ in range(2):
            try:
                cap.read()
            except Exception:  # noqa: BLE001
                pass
        self._cap = cap

    def close(self):
        with self._lock:
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:  # noqa: BLE001
                    pass
                self._cap = None

    def frame(self):
        if self._cap is None:
            raise RuntimeError("摄像头未打开")
        import cv2
        import numpy as np

        with self._lock:
            ok, bgr = False, None
            for _ in range(3):           # 偶尔掉帧，重试几次
                ok, bgr = self._cap.read()
                if ok and bgr is not None:
                    break
        if not ok or bgr is None:
            raise RuntimeError("摄像头没有画面")
        max_w, _fps = QUALITY[self.quality]
        h, w = bgr.shape[:2]
        if w > max_w:
            ratio = max_w / float(w)
            bgr = cv2.resize(bgr, (max_w, int(h * ratio)), interpolation=cv2.INTER_AREA)
        bgra = cv2.cvtColor(bgr, cv2.COLOR_BGR2BGRA)
        return np.ascontiguousarray(bgra), bgra.shape[1], bgra.shape[0]


class CameraTrack:
    """aiortc 视频轨（延迟构造，避免没装 aiortc 时导入即崩）。"""

    @staticmethod
    def make(index: int, quality: str, fps: int):
        import av
        from aiortc.mediastreams import VideoStreamTrack

        src = CameraSource(index, quality)
        src.open()
        fps = max(1, min(30, int(fps or 15)))
        interval = 1.0 / fps

        class _Track(VideoStreamTrack):
            kind = "video"

            def __init__(self):
                super().__init__()
                self._last = 0.0
                self._closed = False

            async def recv(self):
                import asyncio

                pts, time_base = await self.next_timestamp()
                gap = time.monotonic() - self._last
                if gap < interval:
                    await asyncio.sleep(interval - gap)
                self._last = time.monotonic()
                loop = asyncio.get_running_loop()
                arr, w, h = await loop.run_in_executor(None, src.frame)
                frame = av.VideoFrame.from_ndarray(arr, format="bgra")
                frame.pts = pts
                frame.time_base = time_base
                return frame

            def stop(self):
                super().stop()
                if not self._closed:
                    self._closed = True
                    try:
                        src.close()
                    except Exception:  # noqa: BLE001
                        pass

        return _Track()


# ------------------------------------------------------------------- 麦克风
class MicSource:
    """16 位单声道 48k，按 20ms 一帧交给 WebRTC。"""

    RATE = 48000
    SAMPLES = 960

    def __init__(self):
        self._q: queue.Queue = queue.Queue(maxsize=50)
        self._stream = None
        self._lock = threading.Lock()

    def open(self):
        with self._lock:
            if self._stream is not None:
                return
            import sounddevice as sd

            def _cb(indata, frames, time_info, status):  # noqa: ANN001
                try:
                    self._q.put_nowait(bytes(indata))
                except queue.Full:
                    pass

            self._stream = sd.RawInputStream(
                samplerate=self.RATE, blocksize=self.SAMPLES, channels=1,
                dtype="int16", callback=_cb,
            )
            self._stream.start()

    def read(self) -> bytes | None:
        try:
            return self._q.get(timeout=1.0)
        except queue.Empty:
            return None

    def close(self):
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:  # noqa: BLE001
                    pass
                self._stream = None


class MicTrackSource:
    @staticmethod
    def make():
        import av
        from aiortc.mediastreams import AUDIO_PTIME, MediaStreamTrack

        src = MicSource()
        src.open()

        class _Track(MediaStreamTrack):
            kind = "audio"

            def __init__(self):
                super().__init__()
                self._ts = 0
                self._closed = False

            async def recv(self):
                data = await __import__("asyncio").get_running_loop().run_in_executor(
                    None, src.read
                )
                if not data:
                    data = b"\x00" * (src.SAMPLES * 2)
                frame = av.AudioFrame(format="s16", layout="mono", samples=src.SAMPLES)
                frame.sample_rate = src.RATE
                frame.planes[0].update(data)
                frame.pts = self._ts
                frame.time_base = __import__("fractions").Fraction(1, src.RATE)
                self._ts += src.SAMPLES
                return frame

            def stop(self):
                super().stop()
                if not self._closed:
                    self._closed = True
                    try:
                        src.close()
                    except Exception:  # noqa: BLE001
                        pass

        return _Track()


# ------------------------------------------------------- 对讲：手机 → 电脑喇叭
class SpeakerSink:
    """把手机传来的音频写进系统扬声器。"""

    RATE = 48000

    def __init__(self, volume: float = 1.0):
        self._stream = None
        self._lock = threading.Lock()
        self.volume = max(0.0, min(1.0, volume))

    def open(self):
        with self._lock:
            if self._stream is not None:
                return
            import sounddevice as sd

            self._stream = sd.RawOutputStream(
                samplerate=self.RATE, blocksize=960, channels=1, dtype="int16"
            )
            self._stream.start()

    def write(self, data: bytes) -> None:
        with self._lock:
            if self._stream is None:
                return
            try:
                self._stream.write(data)
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:  # noqa: BLE001
                    pass
                self._stream = None


class CameraLive:
    """常驻抓帧：后台线程按 fps 抓一帧、编成 JPEG，页面按需取最新一张。

    为什么不用 WebRTC 视频轨：摄像头轨在某些网卡/驱动组合下会卡在第 5~6 帧，
    JPEG 快照链路更稳，10fps 的带宽（~70KB/s）在校外也完全够用。
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._src = None
        self._thread = None
        self._stop = threading.Event()
        self._jpeg = b""
        self._size = (0, 0)
        self._ts = 0.0
        self._idle = 0.0
        self.index = 0
        self.quality = "standard"
        self.fps = 15

    # ------------------------------------------------------------- 生命周期
    def ensure(self, index: int, quality: str, fps: int):
        with self._lock:
            self._idle = time.time()
            if (self._thread and self._thread.is_alive()
                    and (index, quality, fps) == (self.index, self.quality, self.fps)):
                return
            self._shutdown_locked()
            self.index, self.quality, self.fps = int(index), quality, max(1, min(30, int(fps)))
            self._src = CameraSource(self.index, self.quality)
            self._src.open()
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="camera-live", daemon=True)
            self._thread.start()

    def _shutdown_locked(self):
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(2)
        self._thread = None
        if self._src:
            try:
                self._src.close()
            except Exception:  # noqa: BLE001
                pass
        self._src = None
        self._jpeg = b""

    def stop(self):
        with self._lock:
            self._shutdown_locked()

    # ----------------------------------------------------------------- 采集
    def _loop(self):
        import io as _io

        from PIL import Image

        interval = 1.0 / self.fps
        while not self._stop.is_set():
            t0 = time.time()
            try:
                arr, w, h = self._src.frame()
                img = Image.frombytes("RGBA", (w, h), arr.data, "raw", "BGRA").convert("RGB")
                buf = _io.BytesIO()
                img.save(buf, format="JPEG", quality=72 if self.quality != "hd" else 80)
                with self._lock:
                    self._jpeg = buf.getvalue()
                    self._size = (w, h)
                    self._ts = time.time()
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
            # 30 秒没人取就自己停掉，摄像头灯熄灭
            with self._lock:
                idle_for = time.time() - self._idle
            if idle_for > 30:
                break
            dt = interval - (time.time() - t0)
            if dt > 0:
                time.sleep(dt)

    def latest(self):
        with self._lock:
            self._idle = time.time()
            return self._jpeg, self._size[0], self._size[1], self._ts


CAMERA_LIVE = CameraLive()
