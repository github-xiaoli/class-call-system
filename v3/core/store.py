"""SQLite 存储：名条 / 叫号记录 / 消息 / 事件日志。

只有一台机器、一个进程用，所以用「一把锁 + 一个连接」，不做连接池。
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import DATA_DIR

DB_PATH = DATA_DIR / "app.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS roster (
    number  TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    number  TEXT NOT NULL,
    name    TEXT NOT NULL,
    note    TEXT DEFAULT '',
    teacher TEXT DEFAULT '',
    phrase  TEXT DEFAULT '',
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    text    TEXT NOT NULL,
    teacher TEXT DEFAULT '',
    ts      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    kind   TEXT NOT NULL,
    detail TEXT DEFAULT '',
    ts     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    code     TEXT PRIMARY KEY,     -- 设备识别码
    hostname TEXT NOT NULL,        -- 信令服务器上的主机名
    name     TEXT NOT NULL,        -- 设备显示名
    is_self  INTEGER DEFAULT 0,    -- 是不是本机
    created  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def _exec(self, sql: str, args: tuple = ()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ------------------------------------------------------------- roster
    def roster_list(self) -> list[dict]:
        return self._rows(
            "SELECT number, name FROM roster ORDER BY CAST(number AS INTEGER), number"
        )

    def roster_upsert(self, number: str, name: str) -> None:
        self._exec(
            "INSERT INTO roster(number, name, created) VALUES(?,?,?) "
            "ON CONFLICT(number) DO UPDATE SET name=excluded.name",
            (str(number).strip(), str(name).strip(), _now()),
        )

    def roster_delete(self, number: str) -> None:
        self._exec("DELETE FROM roster WHERE number=?", (str(number).strip(),))

    def roster_clear(self) -> None:
        self._exec("DELETE FROM roster")

    def roster_bulk(self, pairs: list[tuple[str, str]], replace: bool = False) -> int:
        with self._lock:
            if replace:
                self._db.execute("DELETE FROM roster")
            n = 0
            for number, name in pairs:
                number, name = str(number).strip(), str(name).strip()
                if not number or not name:
                    continue
                self._db.execute(
                    "INSERT INTO roster(number, name, created) VALUES(?,?,?) "
                    "ON CONFLICT(number) DO UPDATE SET name=excluded.name",
                    (number, name, _now()),
                )
                n += 1
            self._db.commit()
            return n

    def roster_count(self) -> int:
        return self._rows("SELECT COUNT(*) AS c FROM roster")[0]["c"]

    def roster_find(self, number: str) -> dict | None:
        rows = self._rows("SELECT number, name FROM roster WHERE number=?", (str(number).strip(),))
        return rows[0] if rows else None

    # -------------------------------------------------------------- calls
    def call_add(self, number: str, name: str, note: str, teacher: str, phrase: str) -> dict:
        ts = _now()
        cur = self._exec(
            "INSERT INTO calls(number, name, note, teacher, phrase, ts) VALUES(?,?,?,?,?,?)",
            (number, name, note, teacher, phrase, ts),
        )
        return {
            "id": cur.lastrowid,
            "number": number,
            "name": name,
            "note": note,
            "teacher": teacher,
            "phrase": phrase,
            "ts": ts,
        }

    def call_list(self, limit: int = 300) -> list[dict]:
        return self._rows(
            "SELECT id, number, name, note, teacher, ts FROM calls ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )

    def call_count(self) -> int:
        return self._rows("SELECT COUNT(*) AS c FROM calls")[0]["c"]

    def call_count_today(self) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        return self._rows(
            "SELECT COUNT(*) AS c FROM calls WHERE ts LIKE ?", (today + "%",)
        )[0]["c"]

    def call_clear(self) -> None:
        self._exec("DELETE FROM calls")

    def call_recent_duplicate(self, number: str, teacher: str, minutes: int) -> dict | None:
        """同一老师最近 N 分钟内是否叫过同一学号。"""
        if minutes <= 0:
            return None
        since = (datetime.now() - timedelta(minutes=int(minutes))).strftime("%Y-%m-%d %H:%M:%S")
        rows = self._rows(
            "SELECT id, ts FROM calls WHERE number=? AND teacher=? AND ts>=? "
            "ORDER BY id DESC LIMIT 1",
            (str(number).strip(), teacher or "", since),
        )
        return rows[0] if rows else None

    # ----------------------------------------------------------- messages
    def message_add(self, text: str, teacher: str) -> dict:
        ts = _now()
        cur = self._exec(
            "INSERT INTO messages(text, teacher, ts) VALUES(?,?,?)", (text, teacher, ts)
        )
        return {"id": cur.lastrowid, "text": text, "teacher": teacher, "ts": ts}

    def message_list(self, limit: int = 100) -> list[dict]:
        return self._rows(
            "SELECT id, text, teacher, ts FROM messages ORDER BY id DESC LIMIT ?", (int(limit),)
        )

    # ------------------------------------------------------------- devices
    def device_list(self) -> list[dict]:
        return self._rows(
            "SELECT code, hostname, name, is_self, created FROM devices "
            "ORDER BY is_self DESC, created"
        )

    def device_get(self, code: str) -> dict | None:
        rows = self._rows(
            "SELECT code, hostname, name, is_self, created FROM devices WHERE code=?",
            (str(code).upper(),),
        )
        return rows[0] if rows else None

    def device_by_hostname(self, hostname: str) -> dict | None:
        rows = self._rows(
            "SELECT code, hostname, name, is_self, created FROM devices WHERE hostname=?",
            (str(hostname).lower(),),
        )
        return rows[0] if rows else None

    def device_upsert(self, code: str, hostname: str, name: str, is_self: bool = False) -> dict:
        code = str(code).upper().strip()
        hostname = str(hostname).lower().strip()
        name = str(name).strip()[:40] or hostname
        with self._lock:
            self._db.execute(
                "INSERT INTO devices(code, hostname, name, is_self, created) VALUES(?,?,?,?,?) "
                "ON CONFLICT(code) DO UPDATE SET hostname=excluded.hostname, name=excluded.name",
                (code, hostname, name, 1 if is_self else 0, _now()),
            )
            self._db.commit()
        return self.device_get(code) or {}

    def device_rename(self, code: str, name: str) -> dict:
        self._exec(
            "UPDATE devices SET name=? WHERE code=?", (str(name).strip()[:40], str(code).upper())
        )
        return self.device_get(code) or {}

    def device_delete(self, code: str) -> None:
        self._exec("DELETE FROM devices WHERE code=?", (str(code).upper(),))

    def device_mark_self(self, code: str) -> None:
        with self._lock:
            self._db.execute("UPDATE devices SET is_self=0")
            self._db.execute("UPDATE devices SET is_self=1 WHERE code=?", (str(code).upper(),))
            self._db.commit()

    # ------------------------------------------------------------- events
    def log(self, kind: str, detail: str = "") -> None:
        try:
            self._exec(
                "INSERT INTO events(kind, detail, ts) VALUES(?,?,?)", (kind, detail[:500], _now())
            )
        except sqlite3.Error:
            pass

    def log_list(self, limit: int = 300) -> list[dict]:
        return self._rows(
            "SELECT id, kind, detail, ts FROM events ORDER BY id DESC LIMIT ?", (int(limit),)
        )

    def log_clear(self) -> None:
        self._exec("DELETE FROM events")


STORE = Store()
