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


def list_cameras(max_index: int = 6, refresh: bool = False) -> list[dict]:
    """探测可用摄像头（结果缓存 30 秒，探测本身要 0.3~1 秒）。"""
    now = time.time()
    if not refresh and _CAM_CACHE["list"] and now - _CAM_CACHE["ts"] < 30:
        return _CAM_CACHE["list"]
    out: list[dict] = []
    try:
        import cv2
    except ImportError:
        return [{"index": 0, "name": "默认摄像头"}]
    for i in range(max_index):
        cap = None
        try:
            cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
            if cap and cap.isOpened():
                ok, _ = cap.read()
                if ok:
                    out.append({"index": i, "name": "摄像头 %d" % (i + 1)})
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                if cap:
                    cap.release()
            except Exception:  # noqa: BLE001
                pass
    if not out:
        out = [{"index": 0, "name": "默认摄像头"}]
    _CAM_CACHE["list"] = out
    _CAM_CACHE["ts"] = now
    return out


class CameraSource:
    """单个摄像头；多路并发时共用一个句柄（按索引复用）。"""

    _lock = threading.RLock()
    _pool: dict = {}

    def __init__(self, index: int = 0, quality: str = "standard"):
        self.index = int(index)
        self.quality = quality if quality in QUALITY else "standard"
        self._cap = None
        self._users = 0

    # ------------------------------------------------------------ 句柄管理
    def open(self):
        with CameraSource._lock:
            rec = CameraSource._pool.get(self.index)
            if rec is None:
                import cv2

                cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
                if not cap or not cap.isOpened():
                    raise RuntimeError("打不开摄像头 %d（可能被别的程序占用）" % self.index)
                rec = {"cap": cap, "users": 0, "lock": threading.Lock()}
                CameraSource._pool[self.index] = rec
            rec["users"] += 1
            self._rec = rec
            self._cap = rec["cap"]

    def close(self):
        with CameraSource._lock:
            rec = getattr(self, "_rec", None)
            if not rec:
                return
            rec["users"] -= 1
            if rec["users"] <= 0:
                try:
                    rec["cap"].release()
                except Exception:  # noqa: BLE001
                    pass
                CameraSource._pool.pop(self.index, None)
            self._rec = None
            self._cap = None

    # ---------------------------------------------------------------- 取帧
    def frame(self):
        rec = getattr(self, "_rec", None)
        if not rec:
            raise RuntimeError("摄像头未打开")
        import cv2
        import numpy as np

        with rec["lock"]:
            ok, bgr = rec["cap"].read()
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
