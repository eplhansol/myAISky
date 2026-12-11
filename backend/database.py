"""SQLite 적재 허브 — backend/weather_logs.db

표: weather_logs(id, temperature, condition, timestamp, grid, area)
- 서버가 처음 뜰 때 파일과 표를 자동으로 만든다.
- 모든 쿼리는 ? 자리표시자로 값을 넘겨 SQL 주입을 막는다.
- 요청마다 새 연결을 열고 닫아 FastAPI 스레드 풀에서도 안전하게 쓴다.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

DB_PATH = Path(os.getenv("MYAISKY_DB", Path(__file__).resolve().parent / "weather_logs.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS weather_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    temperature REAL    NOT NULL,
    condition   TEXT    NOT NULL,
    timestamp   TEXT    NOT NULL           -- KST ISO 8601 (예: 2026-12-11T10:00:00+09:00)
);
CREATE INDEX IF NOT EXISTS idx_weather_logs_timestamp ON weather_logs(timestamp);
"""


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL")  # 읽기와 쓰기가 서로 막지 않게
        conn.executescript(SCHEMA)
        # 예전 DB 에는 격자·지역 칸이 없다 → 있으면 두고, 없으면 붙인다
        cols = {r[1] for r in conn.execute("PRAGMA table_info(weather_logs)")}
        if "grid" not in cols:
            conn.execute("ALTER TABLE weather_logs ADD COLUMN grid TEXT")   # 기상청 격자 "nx,ny"
        if "area" not in cols:
            conn.execute("ALTER TABLE weather_logs ADD COLUMN area TEXT")   # 격자가 가리키는 행정구역


def insert_log(temperature: float, condition: str, timestamp: str,
               grid: Optional[str] = None, area: Optional[str] = None) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO weather_logs (temperature, condition, timestamp, grid, area) VALUES (?, ?, ?, ?, ?)",
            (float(temperature), str(condition), str(timestamp), grid, area),
        )
        row = conn.execute("SELECT * FROM weather_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_logs(limit: int = 50, since: Optional[str] = None) -> list[dict]:
    sql = "SELECT * FROM weather_logs"
    params: list = []
    if since:
        sql += " WHERE timestamp >= ?"
        params.append(since)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_log(log_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM weather_logs WHERE id = ?", (int(log_id),)).fetchone()
    return dict(row) if row else None


def count_logs() -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM weather_logs").fetchone()[0]


def has_timestamp(timestamp: str, grid: Optional[str] = None) -> bool:
    """같은 관측 시각·같은 격자가 이미 적재돼 있는지."""
    with get_conn() as conn:
        return conn.execute("SELECT 1 FROM weather_logs WHERE timestamp = ? AND grid IS ? LIMIT 1",
                            (str(timestamp), grid)).fetchone() is not None
