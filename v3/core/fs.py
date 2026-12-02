r"""文件服务：给「文件传输」页用。

教室电脑是老师自己的电脑，所以不锁目录（否则没法给手机传桌面上的课件），
但做了这几件事：
- 只允许绝对路径，相对路径一律当成非法；
- 拒绝写系统关键目录（Windows\System32 等），避免误删；
- 上传先写 .part 再改名，半截文件不会覆盖掉原文件；
- 分块读写，1G 的课件也不会吃满内存。
"""
from __future__ import annotations

import os
import shutil
import string
from datetime import datetime
from pathlib import Path

_BLOCK_WRITE = (
    "windows\\system32",
    "windows\\syswow64",
    "windows\\winsxs",
    "program files",
    "program files (x86)",
)


def _human(n: int) -> str:
    step = 1024.0
    val = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < step or unit == "TB":
            return ("%d %s" % (val, unit)) if unit == "B" else ("%.1f %s" % (val, unit))
        val /= step
    return "%d B" % n


class FileService:
    # ------------------------------------------------------------------ 基础
    @staticmethod
    def _abs(path: str) -> Path:
        p = Path(str(path or "")).expanduser()
        if not p.is_absolute():
            raise ValueError("路径必须是绝对路径")
        return p

    @staticmethod
    def _writable(p: Path) -> None:
        low = str(p).lower()
        for bad in _BLOCK_WRITE:
            if bad in low:
                raise PermissionError("这个目录受系统保护，不允许写入")

    def drives(self) -> list[dict]:
        out = []
        for letter in string.ascii_uppercase:
            root = Path(letter + ":\\")
            if root.exists():
                out.append({"name": letter + ":", "path": str(root)})
        home = Path.home()
        for label, sub in (("桌面", "Desktop"), ("文档", "Documents"), ("下载", "Downloads")):
            p = home / sub
            if p.exists():
                out.append({"name": label, "path": str(p)})
        if home.exists():
            out.append({"name": "用户目录", "path": str(home)})
        return out

    def list(self, path: str) -> dict:
        p = self._abs(path)
        if not p.exists():
            raise FileNotFoundError("目录不存在")
        if not p.is_dir():
            raise NotADirectoryError("这不是一个目录")
        entries = []
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        st = e.stat()
                    except OSError:
                        continue
                    is_dir = e.is_dir()
                    entries.append(
                        {
                            "name": e.name,
                            "is_dir": is_dir,
                            "size": 0 if is_dir else st.st_size,
                            "size_text": "—" if is_dir else _human(st.st_size),
                            "mtime": datetime.fromtimestamp(st.st_mtime).strftime(
                                "%Y-%m-%d %H:%M"
                            ),
                            "ext": "" if is_dir else os.path.splitext(e.name)[1].lower(),
                        }
                    )
        except PermissionError as e:
            raise PermissionError("没有权限读取这个目录") from e
        entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        parent = str(p.parent) if p.parent != p else ""
        return {"path": str(p), "parent": parent, "entries": entries}

    # ------------------------------------------------------------------ 变更
    def mkdir(self, path: str, name: str) -> str:
        base = self._abs(path)
        name = (name or "").strip().strip("\\/")
        if not name:
            raise ValueError("文件夹名不能为空")
        target = base / name
        self._writable(target)
        target.mkdir(parents=False, exist_ok=False)
        return str(target)

    def rename(self, path: str, new_name: str) -> str:
        src = self._abs(path)
        new_name = (new_name or "").strip()
        if not new_name or "\\" in new_name or "/" in new_name:
            raise ValueError("新名字不合法")
        dst = src.with_name(new_name)
        self._writable(dst)
        if dst.exists():
            raise FileExistsError("同名文件已存在")
        src.rename(dst)
        return str(dst)

    def move(self, path: str, dest_dir: str) -> str:
        src = self._abs(path)
        dest = self._abs(dest_dir)
        self._writable(dest)
        target = dest / src.name
        if target.exists():
            raise FileExistsError("目标目录里已有同名项")
        shutil.move(str(src), str(target))
        return str(target)

    def delete(self, path: str) -> None:
        p = self._abs(path)
        self._writable(p)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        else:
            raise FileNotFoundError("文件不存在")

    # ------------------------------------------------------------------ 传输
    def child(self, path: str, name: str) -> Path:
        """取目录下某个子项，挡掉 ../ 逃逸。"""
        base = self._abs(path)
        name = os.path.basename(str(name).replace("\\", "/"))
        if not name or name in (".", ".."):
            raise ValueError("文件名不合法")
        return base / name

    def save_stream(self, path: str, name: str, stream, chunks: bool = True) -> dict:
        target = self.child(path, name)
        self._writable(target)
        tmp = target.with_name(target.name + ".part")
        written = 0
        with open(tmp, "wb") as f:
            while True:
                chunk = stream()
                if not chunk:
                    break
                f.write(chunk)
                written += len(chunk)
                if not chunks:
                    break
        os.replace(tmp, target)
        return {"name": target.name, "size": written, "size_text": _human(written)}

    def read_chunks(self, path: str, size: int = 256 * 1024):
        p = self._abs(path)
        if not p.is_file():
            raise FileNotFoundError("文件不存在")
        with open(p, "rb") as f:
            while True:
                data = f.read(size)
                if not data:
                    break
                yield data

    def stat(self, path: str) -> dict:
        p = self._abs(path)
        st = p.stat()
        return {
            "path": str(p),
            "name": p.name,
            "is_dir": p.is_dir(),
            "size": st.st_size,
            "size_text": _human(st.st_size),
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        }


FS = FileService()
